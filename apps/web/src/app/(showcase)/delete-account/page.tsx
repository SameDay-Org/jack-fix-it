import type { Metadata } from "next";

import { DeleteAccountPage } from "@/features/legal/delete-account-page";
import { deleteAccountMetadata } from "@/features/legal/metadata";

export function generateMetadata(): Promise<Metadata> {
  return deleteAccountMetadata("en");
}

export default function Page() {
  return <DeleteAccountPage locale="en" />;
}
