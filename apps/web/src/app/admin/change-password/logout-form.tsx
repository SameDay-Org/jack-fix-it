"use client";

import { Button } from "@/components/ui/button";
import { useRunning } from "@/lib/public-form/running";

import { logout } from "../logout/actions";

/** The way out of the change page. In the server's HTML, so its press waits for the script (#750). */
export function LogoutForm({ label }: { label: string }) {
  const running = useRunning();
  return (
    <form action={logout} className="flex justify-center">
      <Button type="submit" variant="ghostOnNavy" disabled={!running}>
        {label}
      </Button>
    </form>
  );
}
