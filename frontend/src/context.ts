import { createContext, useContext } from "react";
import type { Me, Repo } from "./api";

export interface AppState {
  me: Me;
  repos: Repo[];
  repo: Repo | null;
  snapshotId: number | null;
  setRepo: (name: string) => void;
  setSnapshot: (id: number) => void;
  refreshRepos: () => void;
}

export const AppCtx = createContext<AppState | null>(null);
export function useApp(): AppState {
  const v = useContext(AppCtx);
  if (!v) throw new Error("AppCtx missing");
  return v;
}
