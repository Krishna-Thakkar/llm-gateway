/** Who is logged in, for every page that needs to know. */

import { createContext, use } from "react";
import type { User } from "./api";

export const ME = ["me"];

export const UserContext = createContext<User | null>(null);

/** Whether to show buttons that change something. The server checks it again. */
export function useCanEdit(): boolean {
  return use(UserContext)?.role === "admin";
}
