import type { Metadata } from "next";

import { LegalPage } from "@/features/legal/legal-page";
import { legalMetadata } from "@/features/legal/metadata";

export function generateMetadata(): Promise<Metadata> {
  return legalMetadata("es", "privacy");
}

export default function Page() {
  return <LegalPage locale="es" document="privacy" />;
}
