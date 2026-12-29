"use client";

import { useEffect } from "react";
import { readActiveScenario } from "@/config/mockConfig";

/** Remembers a `?kitchen=<scenario>` query from any page for this tab session (mock only). */
export function SessionBootstrap() {
  useEffect(() => {
    readActiveScenario();
  }, []);
  return null;
}
