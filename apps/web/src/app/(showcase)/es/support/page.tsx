import type { Metadata } from "next";

import { supportMetadata } from "@/features/support/metadata";
import { SupportPage } from "@/features/support/support-page";

export function generateMetadata(): Promise<Metadata> {
  return supportMetadata("es");
}

export default function Page() {
  return <SupportPage locale="es" />;
}
