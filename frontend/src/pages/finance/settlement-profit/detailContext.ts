import { createContext } from "react";
import type { PageFilter } from "./settlementProfitApi";

export const DetailScope = createContext<{ request: PageFilter; userId?: number } | null>(null);
export const InlineDetail = createContext(false);
