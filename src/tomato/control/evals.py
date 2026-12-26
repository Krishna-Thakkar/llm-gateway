"""Datasets, and runs that compare prompt versions on several models."""

import uuid
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field, StringConstraints
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from tomato.control.login import User, admin_only, current_user
from tomato.control.prompts import find_prompt, to_version_view
from tomato.shared.errors import ApiError
from tomato.shared.evals import Scorer
from tomato.shared.tables import (
    DatasetItemRow,
    DatasetRow,
    EvalResultRow,
    EvalRunRow,
    ModelRow,
    PromptRow,
    TraceRow,
)

router = APIRouter(prefix="/api", tags=["evals"], dependencies=[Depends(current_user)])

MAX_RUNS_SHOWN = 100

DatasetName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
Value = Annotated[str, StringConstraints(max_length=20_000)] | int | float


class DatasetItem(BaseModel):
    """One question: the variables for the prompt, and the expected answer."""

    variables: dict[str, Value]
    expected: str = Field(min_length=1, max_length=20_000)


class DatasetInput(BaseModel):
    """A new dataset. It cannot be changed later, so that old runs stay comparable."""

    name: DatasetName
    scorer: Scorer
    json_field: str | None = Field(None, max_length=200)
    items: list[DatasetItem] = Field(min_length=1, max_length=200)


class DatasetView(BaseModel):
    """A dataset with its questions."""

    id: uuid.UUID
    name: str
    scorer: Scorer
    json_field: str | None
    created_at: datetime
    items: list[DatasetItem]


class RunInput(BaseModel):
    """What to compare. Every version answers every question on every model."""

    prompt: str
    versions: list[int] = Field(min_length=1, max_length=4)
    models: list[str] = Field(min_length=1, max_length=4)
    dataset_id: uuid.UUID


class RunView(BaseModel):
    """A run and how far it is."""

    id: uuid.UUID
    prompt: str
    versions: list[int]
    models: list[str]
    dataset_id: uuid.UUID
    dataset: str
    created_by: str
    created_at: datetime
    finished_at: datetime | None
    done: int
    total: int


class Combination(BaseModel):
    """How one version did on one model."""

    version: int
    model: str
    answers: int
    correct: int
    # Answers that never came. They count as wrong.
    failed: int
    p50: float | None
    p95: float | None
    cost_micro_inr: int


class AnswerView(BaseModel):
    """One answer."""

    version: int
    model: str
    correct: bool
    failed: bool
    output: str
    note: str | None
    trace_id: str | None


class ItemReport(BaseModel):
    """One question with all its answers."""

    position: int
    variables: dict[str, Any]
    expected: str
    # Whether two versions got different results on the same model.
    disagree: bool
    answers: list[AnswerView]


class RunReport(RunView):
    """A run with its results so far."""

    scorer: Scorer
    production_version: int | None
    combinations: list[Combination]
    items: list[ItemReport]


@router.get("/datasets")
async def list_datasets(request: Request) -> list[DatasetView]:
    """All datasets, newest first."""
    query = select(DatasetRow).order_by(DatasetRow.created_at.desc())
    async with request.app.state.sessions() as session:
        rows = await session.scalars(query)
        return [DatasetView.model_validate(row, from_attributes=True) for row in rows]


@router.post("/datasets", status_code=201, dependencies=[Depends(admin_only)])
async def create_dataset(request: Request, body: DatasetInput) -> DatasetView:
    """Save a dataset."""
    if body.scorer == "json_field" and not body.json_field:
        message = "json_field: Name the field of the JSON answer to compare"
        raise ApiError(422, message, "invalid_value", "json_field")
    items = [
        DatasetItemRow(position=position, variables=item.variables, expected=item.expected)
        for position, item in enumerate(body.items, 1)
    ]
    field = body.json_field if body.scorer == "json_field" else None
    row = DatasetRow(name=body.name, scorer=body.scorer, json_field=field, items=items)
    async with request.app.state.sessions() as session:
        session.add(row)
        try:
            await session.commit()
        except IntegrityError as error:
            message = "name: There is a dataset with this name already"
            raise ApiError(409, message, "name_taken", "name") from error
        # The database fills in some columns of a new row.
        await session.refresh(row)
    return DatasetView.model_validate(row, from_attributes=True)


@router.get("/eval-runs")
async def list_runs(request: Request) -> list[RunView]:
    """The newest runs."""
    query = select(EvalRunRow).order_by(EvalRunRow.created_at.desc()).limit(MAX_RUNS_SHOWN)
    async with request.app.state.sessions() as session:
        runs = list(await session.scalars(query))
        return [RunView(**await summarise(session, run)) for run in runs]


@router.post("/eval-runs", status_code=201)
async def create_run(
    request: Request, body: RunInput, user: Annotated[User, Depends(admin_only)]
) -> RunView:
    """Save a run. The job worker finds it within a second."""
    async with request.app.state.sessions() as session:
        prompt = await find_prompt(session, body.prompt)
        dataset = await session.get(DatasetRow, body.dataset_id)
        if dataset is None:
            raise ApiError(404, "There is no such dataset", "not_found", "dataset_id")
        check_versions(prompt, body.versions, dataset)
        await check_models(request, session, body.models)
        run = EvalRunRow(
            prompt=prompt,
            dataset=dataset,
            versions=sorted(set(body.versions)),
            models=list(dict.fromkeys(body.models)),
            created_by=user.email,
        )
        session.add(run)
        await session.commit()
        await session.refresh(run)
        return RunView(**await summarise(session, run))


@router.get("/eval-runs/{run_id}")
async def show_run(request: Request, run_id: uuid.UUID) -> RunReport:
    """The report of a run. It fills up while the run goes on."""
    async with request.app.state.sessions() as session:
        run = await session.get(EvalRunRow, run_id)
        if run is None:
            raise ApiError(404, "There is no such run", "not_found")
        return RunReport(
            **await summarise(session, run),
            scorer=run.dataset.scorer,
            production_version=run.prompt.production_version,
            combinations=await read_combinations(session, run),
            items=await read_items(session, run),
        )


def check_versions(prompt: PromptRow, versions: list[int], dataset: DatasetRow) -> None:
    """Refuse a run in which every request would fail for a missing version or variable."""
    known = {row.version: to_version_view(row).variables for row in prompt.versions}
    for version in versions:
        if version not in known:
            message = f"versions: This prompt has no version {version}"
            raise ApiError(422, message, "invalid_value", "versions")
        for item in dataset.items:
            missing = [name for name in known[version] if name not in item.variables]
            if missing:
                message = (
                    f"dataset_id: Version {version} needs the variable {missing[0]}, "
                    f"and question {item.position} of this dataset does not have it"
                )
                raise ApiError(422, message, "invalid_value", "dataset_id")


async def check_models(request: Request, session: AsyncSession, models: list[str]) -> None:
    """Refuse models that the gateway would not know, because it would choose others for them."""
    providers = request.app.state.settings.provider_names
    query = select(ModelRow.name).where(ModelRow.enabled, ModelRow.provider.in_(providers))
    known = set(await session.scalars(query))
    if not known.issuperset(models):
        raise ApiError(422, "models: One of the models is not in use", "invalid_value", "models")


async def summarise(session: AsyncSession, run: EvalRunRow) -> dict[str, Any]:
    """The fields of a `RunView`."""
    count = select(func.count()).select_from(EvalResultRow).where(EvalResultRow.run_id == run.id)
    return {
        "id": run.id,
        "prompt": run.prompt.name,
        "versions": run.versions,
        "models": run.models,
        "dataset_id": run.dataset_id,
        "dataset": run.dataset.name,
        "created_by": run.created_by,
        "created_at": run.created_at,
        "finished_at": run.finished_at,
        "done": await session.scalar(count),
        "total": len(run.dataset.items) * len(run.versions) * len(run.models),
    }


async def read_combinations(session: AsyncSession, run: EvalRunRow) -> list[Combination]:
    """The numbers for each version on each model. Time and cost come from the traces."""
    answered = ~EvalResultRow.failed

    def percentile(share: float) -> Any:  # noqa: ANN401
        """A percentile of the time until the whole answer."""
        return func.percentile_cont(share).within_group(TraceRow.total_ms).filter(answered)

    query = (
        select(
            EvalResultRow.version,
            EvalResultRow.model,
            func.count().label("answers"),
            func.count().filter(EvalResultRow.correct).label("correct"),
            func.count().filter(EvalResultRow.failed).label("failed"),
            percentile(0.5).label("p50"),
            percentile(0.95).label("p95"),
            func.coalesce(func.sum(TraceRow.cost_micro_inr), 0).label("cost_micro_inr"),
        )
        .outerjoin(TraceRow, TraceRow.id == EvalResultRow.trace_id)
        .where(EvalResultRow.run_id == run.id)
        .group_by(EvalResultRow.version, EvalResultRow.model)
        .order_by(EvalResultRow.model, EvalResultRow.version)
    )
    return [Combination(**row) for row in (await session.execute(query)).mappings()]


async def read_items(session: AsyncSession, run: EvalRunRow) -> list[ItemReport]:
    """Every question with the answers to it so far."""
    query = (
        select(EvalResultRow)
        .where(EvalResultRow.run_id == run.id)
        .order_by(EvalResultRow.model, EvalResultRow.version)
    )
    answers: dict[int, list[AnswerView]] = {}
    for row in await session.scalars(query):
        view = AnswerView.model_validate(row, from_attributes=True)
        answers.setdefault(row.item, []).append(view)
    return [
        ItemReport(
            position=item.position,
            variables=item.variables,
            expected=item.expected,
            disagree=versions_disagree(answers.get(item.position, [])),
            answers=answers.get(item.position, []),
        )
        for item in run.dataset.items
    ]


def versions_disagree(answers: list[AnswerView]) -> bool:
    """Whether one model was right with one version and wrong with another."""
    results: dict[str, set[bool]] = {}
    for answer in answers:
        results.setdefault(answer.model, set()).add(answer.correct)
    return any(len(found) > 1 for found in results.values())
