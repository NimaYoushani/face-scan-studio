import { type ReactNode, createContext, useContext } from "react";
import { api } from "../services/api";
import type { ServerInfo } from "../types/api";
import { type AsyncState, useAsync } from "./hooks";

const InfoContext = createContext<AsyncState<ServerInfo> | null>(null);

/** Server information (provider, HTTPS, LAN address, warnings) for the signed-in operator. */
export function InfoProvider({ children }: { children: ReactNode }) {
  const state = useAsync(() => api.info(), []);
  return <InfoContext.Provider value={state}>{children}</InfoContext.Provider>;
}

export function useInfo(): AsyncState<ServerInfo> {
  const v = useContext(InfoContext);
  if (!v) throw new Error("useInfo must be used inside <InfoProvider>");
  return v;
}
