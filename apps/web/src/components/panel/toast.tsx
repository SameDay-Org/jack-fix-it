"use client";

import { CircleAlert, CircleCheck, X } from "lucide-react";
import { useSyncExternalStore, type ReactNode } from "react";

import {
  dismissToast,
  subscribeToasts,
  toastsNow,
  toastsOnServer,
  type ToastTone,
} from "./toast-store";

const ICON = {
  success: { icon: CircleCheck, className: "text-panel-success" },
  error: { icon: CircleAlert, className: "text-panel-danger" },
} as const;

/** One message: the icon says its kind (not only its color), the button takes it away. */
export function Toast({
  tone,
  children,
  dismissLabel,
  onDismiss,
}: {
  tone: ToastTone;
  children: ReactNode;
  dismissLabel: string;
  onDismiss: () => void;
}) {
  const { icon: Icon, className } = ICON[tone];
  return (
    <div
      data-tone={tone}
      className="pointer-events-auto flex w-full animate-panel-enter items-start gap-3 rounded-md border border-panel-line bg-panel-raised py-2 pr-2 pl-4 shadow-panel-overlay sm:w-96"
    >
      <Icon aria-hidden className={`mt-2.5 size-5 shrink-0 ${className}`} />
      <p className="min-w-0 flex-1 py-2.5 text-sm break-words text-panel-ink">{children}</p>
      {/* 40 px to the eye; the area that takes a finger is 48 px below 1024 px. */}
      <button
        type="button"
        aria-label={dismissLabel}
        onClick={onDismiss}
        className="relative grid size-10 shrink-0 place-items-center rounded-pill text-panel-muted after:absolute after:-inset-1 lg:after:hidden outline-none hover:bg-panel-sunken hover:text-panel-ink focus-visible:ring-2 focus-visible:ring-panel-brand-ink"
      >
        <X aria-hidden className="size-4" />
      </button>
    </div>
  );
}

/**
 * Where toasts appear: bottom right, the full width on a phone. Two live regions that are
 * always in the page, so a screen reader announces what lands in them: a success politely
 * (`status`), an error at once (`alert`).
 */
export function Toaster({ dismissLabel }: { dismissLabel: string }) {
  const items = useSyncExternalStore(subscribeToasts, toastsNow, toastsOnServer);
  const region = (tone: ToastTone): ReactNode =>
    items
      .filter((item) => item.tone === tone)
      .map((item) => (
        <Toast
          key={item.id}
          tone={tone}
          dismissLabel={dismissLabel}
          onDismiss={() => dismissToast(item.id)}
        >
          {item.message}
        </Toast>
      ));
  return (
    <div className="pointer-events-none fixed inset-x-4 bottom-4 z-50 flex flex-col items-end gap-2">
      <div role="alert" className="flex w-full flex-col items-end gap-2">
        {region("error")}
      </div>
      <div role="status" className="flex w-full flex-col items-end gap-2">
        {region("success")}
      </div>
    </div>
  );
}
