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
  // A tip the customer only started to pay also blocks the pro: there may never be a payout.
  "account.delete.blocked.payoutPending": [
    "A payout or a tip for you hasn't closed yet. Try again later.",
    "Un cobro o una propina para ti aún no se ha cerrado. Inténtalo más tarde.",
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
  // Staff can give the money back by hand afterwards, which the app never learns.
  "cancellation.money.failed": [
    "We couldn't send {{amount}} back automatically. Talk to John about it.",
    "No pudimos enviar {{amount}} de vuelta automáticamente. Habla con John al respecto.",
  ],
  "cancellation.cost.free": [
    "Cancelling is free: we'll send back the full {{amount}}.",
    "Cancelar no tiene costo: te enviaremos de vuelta el total de {{amount}}.",
  ],
  "cancellation.cost.fee": [
    "Cancelling now costs {{fee}} ({{rate}} of the job price). We'll send back {{amount}}.",
    "Cancelar ahora cuesta {{fee}} ({{rate}} del precio del trabajo). Te enviaremos de vuelta {{amount}}.",
  ],
  // The decision on record: the payout can still wait, and money may have moved outside the app.
  "disputes.status.resolution.released": [
    "Our team reviewed the report and decided to pay the pro for this job.",
    "Nuestro equipo revisó el reporte y decidió pagarle al profesional por este trabajo.",
  ],
  // Also payouts that failed or wait for the pro's setup, and a tip on a job already paid.
  "earnings.figure.on_the_way.label": ["Not paid out yet", "Aún no te pagamos"],
  "earnings.figure.on_the_way.body": [
    "Jobs and tips we haven't paid you for yet.",
    "Trabajos y propinas que aún no te hemos pagado.",
  ],
  "earnings.status.on_the_way": ["Not paid out yet", "Aún no te pagamos"],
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
