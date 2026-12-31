/**
 * The page's service-hours controller, created on first use in the browser.
 * Live: the backend's `/api/service-hours` and the session's stock. Mock: the
 * demo kitchen's all-day snapshot (src/services/mockServiceHours.ts).
 */
import { IS_MOCK } from "@/config/appMode";
import { getApiServices } from "@/services/api/client";
import { mockHoursSource } from "@/services/mockServiceHours";
import { ServiceHoursController } from "./serviceHours";

let controller: ServiceHoursController | null = null;

export function getHoursController(): ServiceHoursController {
  if (controller) return controller;
  if (IS_MOCK) {
    controller = new ServiceHoursController({ hours: mockHoursSource });
  } else {
    const services = getApiServices();
    controller = new ServiceHoursController({
      hours: services.hours,
      stock: {
        ready: () => services.session.snapshot().status === "active",
        getStock: (options) => services.hours.getStock(options),
      },
    });
  }
  return controller;
}

/** Tells the controller that an answer suggests the service changed. Safe in any mode. */
export function serviceMayHaveChanged(): void {
  if (typeof window === "undefined") return;
  getHoursController().serviceChanged();
}
