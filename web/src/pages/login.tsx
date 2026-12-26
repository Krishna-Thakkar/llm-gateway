/** The page for everyone who is not logged in. */

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api, type User } from "../api";
import { Button, Field } from "../ui";
import { ME } from "../user";

/** Email and password. After that the page at the current address opens. */
export function LoginPage() {
  const client = useQueryClient();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const login = useMutation({
    mutationFn: () => api<User>("/api/login", "POST", { email, password }),
    onSuccess: (user) => client.setQueryData(ME, user),
  });
  return (
    <main className="mx-auto max-w-sm px-6 pt-[18vh]">
      <h1 className="mb-6">Log in to Tomato gateway</h1>
      <form
        className="space-y-4"
        onSubmit={(event) => {
          event.preventDefault();
          login.mutate();
        }}
      >
        <Field
          label="Email"
          type="email"
          autoComplete="username"
          required
          value={email}
          onChange={(event) => setEmail(event.target.value)}
        />
        <Field
          label="Password"
          type="password"
          autoComplete="current-password"
          required
          value={password}
          onChange={(event) => setPassword(event.target.value)}
        />
        {login.error && (
          <p role="alert" className="text-failed">
            {login.error.message}
          </p>
        )}
        <Button primary type="submit" disabled={login.isPending} className="w-full">
          Log in
        </Button>
      </form>
    </main>
  );
}
