import en from "./locales/en.json";
import es from "./locales/es.json";

/**
 * What the app says about money that moves out of its sight (#903), word for word. Each sentence
 * was checked in the API on every path that shows it: it says what the API has on record or what
 * we did, never that money arrived or will. A change here is a new claim, so check it there first.
 */
const SENTENCES: Record<string, readonly [en: string, es: string]> = {
  // Said once the API has the choice, and shown on a declined tip.
  "tips.skipped": ["No tip added", "Sin propina"],
  // The API also refuses when nothing is being charged.
  "tips.inProgress": [
    "We can't change this tip right now. Try again in a moment.",
    "Ahora no podemos cambiar esta propina. Inténtalo de nuevo en un momento.",
  ],
  "account.delete.blocked.activeQuote": [
    "You have a quote that hasn't closed yet. Try again once it has.",
    "Tienes un presupuesto que aún no se ha cerrado. Inténtalo cuando se cierre.",
  ],
  "account.delete.blocked.refundPending": [
    "A payment we're sending back to you hasn't closed yet. Try again later.",
    "Un pago que te enviamos de vuelta aún no se ha cerrado. Inténtalo más tarde.",
  ],
  "account.delete.blocked.payoutPending": [
    "One of your payouts hasn't closed yet. Try again later.",
    "Uno de tus cobros aún no se ha cerrado. Inténtalo más tarde.",
  ],
  // Paid at Stripe and not booked yet looks the same as not paid.
  "jobs.booking.body": [
    "Once your payment is confirmed, your pro and their progress show up here. This page updates on its own.",
    "Cuando se confirme tu pago, aquí verás a tu profesional y su avance. Esta página se actualiza sola.",
  ],
  "receipt.notYet": [
    "Your receipt shows here once your payment is confirmed.",
    "Tu recibo aparece aquí cuando se confirme tu pago.",
  ],
  // A payment sent back can still be turned down by the bank after Stripe took it.
  "jobs.support.refunded": [
    "We sent your payment for this job back to your payment method.",
    "Enviamos tu pago de este trabajo de vuelta a tu método de pago.",
  ],
  "disputes.status.resolution.refunded": [
    "Our team reviewed the report, and we sent your payment for this job back to your payment method.",
    "Nuestro equipo revisó el reporte y enviamos tu pago de este trabajo de vuelta a tu método de pago.",
  ],
  "disputes.status.resolution.partial_release": [
    "Our team reviewed the report, and we sent part of your payment back to your payment method.",
    "Nuestro equipo revisó el reporte y enviamos parte de tu pago de vuelta a tu método de pago.",
  ],
  "cancellation.money.succeeded": [
    "We sent {{amount}} back to your payment method.",
    "Enviamos {{amount}} de vuelta a tu método de pago.",
  ],
  "cancellation.money.pending": [
    "{{amount}} still has to go back to your payment method. We're working on it.",
    "{{amount}} todavía tiene que volver a tu método de pago. Estamos en ello.",
  ],
  "receipt.returned": ["Sent back to your payment method", "Enviado de vuelta a tu método de pago"],
  "receipt.status.returned": ["Sent back", "Enviado de vuelta"],
  "receipt.status.partly_returned": ["Partly sent back", "Enviado en parte"],
  // The customer did pay for the job: only the fee is never theirs when the pro cancels.
  "jobs.support.cancelledByPro": [
    "You don't pay a cancellation fee. You can start a new request to find another pro.",
    "No pagas ningún cargo por cancelación. Puedes empezar una nueva solicitud para encontrar otro profesional.",
  ],
  "cancellation.pro.cost": [
    "There's no cancellation fee for {{name}}. You won't be paid for this job.",
    "No hay cargo por cancelación para {{name}}. No recibirás pago por este trabajo.",
  ],
};

/** The string at a dotted key; undefined once the key is gone. */
const textAt = (catalog: unknown, key: string): unknown =>
  key
    .split(".")
    .reduce<unknown>((node, part) => (node as Record<string, unknown>)?.[part], catalog);

it.each(Object.entries(SENTENCES))("%s says only what was checked", (key, [english, spanish]) => {
  expect(textAt(en, key)).toBe(english);
  expect(textAt(es, key)).toBe(spanish);
});
