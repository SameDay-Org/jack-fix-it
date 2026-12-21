import type { SessionUser } from "@/api";

/** Only customers and pros receive pushes: the API refuses a device from any other role. */
export const receivesPushes = (role: SessionUser["role"]): boolean =>
  role === "customer" || role === "pro";
