import type { Metadata } from "next";

import { LegalPage } from "@/features/legal/legal-page";
import { legalMetadata } from "@/features/legal/metadata";

export function generateMetadata(): Promise<Metadata> {
  return legalMetadata("en", "proAgreement");
}

export default function Page() {
  return <LegalPage locale="en" document="proAgreement" />;
}
