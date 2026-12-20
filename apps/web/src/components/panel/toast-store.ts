export type ToastTone = "success" | "error";
export type ToastItem = { id: number; tone: ToastTone; message: string };

/** A success leaves by itself after this long; an error stays until it is dismissed. */
export const TOAST_SUCCESS_MS = 5000;

const NONE: ToastItem[] = [];
const listeners = new Set<() => void>();
let items = NONE;
let nextId = 1;

function set(next: ToastItem[]): void {
  items = next;
  for (const listener of listeners) listener();
}

/** Shows a message over the page (browser only: a toast answers something the person did). */
export function toast(tone: ToastTone, message: string): number {
  const id = nextId++;
  set([...items, { id, tone, message }]);
  if (tone === "success") setTimeout(() => dismissToast(id), TOAST_SUCCESS_MS);
  return id;
}

export function dismissToast(id: number): void {
  if (items.some((item) => item.id === id)) set(items.filter((item) => item.id !== id));
}

export function subscribeToasts(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export const toastsNow = (): ToastItem[] => items;
/** The server renders no toast. */
export const toastsOnServer = (): ToastItem[] => NONE;
