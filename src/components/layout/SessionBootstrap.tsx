"use client";

import { useEffect } from "react";
import { readActiveScenario } from "@/config/mockConfig";

/** Mock builds only: remembers a `?kitchen=<scenario>` query from any page for this tab session. */
export function SessionBootstrap() {
  useEffect(() => {
    readActiveScenario();
  }, []);
  return null;
}
