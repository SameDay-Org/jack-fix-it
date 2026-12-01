import type { DELETE_ACCOUNT_EN } from "./delete-account-en";

// The account deletion page in Spanish: the translation of delete-account-en.ts, with the same
// keys. The app's labels are the app's Spanish words ("Cuenta", "Eliminar cuenta"). The email
// subject stays “Account deletion”, the one support looks for.
export const DELETE_ACCOUNT_ES: typeof DELETE_ACCOUNT_EN = {
  title: "Elimina tu cuenta de John Got It",
  description:
    "Cómo eliminar tu cuenta de John Got It y tus datos: los pasos en la app, qué se borra, qué se conserva y por qué, y cómo pedírnoslo por correo.",
  intro:
    "Puedes eliminar tu cuenta de John Got It en la app en cualquier momento. Esta página explica cómo, qué se borra, y qué se conserva y por qué.",
  steps: {
    title: "Elimina tu cuenta en la app",
    items: {
      open: "Abre la app de John Got It.",
      account: "Ve a Cuenta.",
      choose: "Elige Eliminar cuenta.",
      password: "Escribe tu contraseña actual.",
      confirm: "Confirma.",
    },
    after:
      "Tu cuenta se elimina en cuanto confirmas, y se cierra tu sesión en todos tus dispositivos. Una cuenta eliminada no se puede recuperar.",
  },
  refused: {
    title: "Cuándo la app aún no puede eliminar tu cuenta",
    intro: "La app no elimina una cuenta mientras algo sigue en curso. Te muestra el motivo:",
    items: {
      paymentInProgress: "Todavía se está haciendo un pago, incluida una propina.",
      activeJob: "Un trabajo aún no ha terminado.",
      openDispute: "Hay una disputa abierta.",
      refundPending: "Un reembolso todavía no ha llegado a la tarjeta.",
      activeQuote:
        "Como Profesional, tienes una cotización que sigue abierta o en proceso de pago.",
      payoutPending: "Como Profesional, todavía está en camino un pago o una propina para ti.",
    },
    after: "Termínalo o cancélalo, o espera a que se resuelva, y vuelve a intentarlo.",
  },
  noApp: {
    title: "Si no puedes abrir la app",
    body: "Escribe a {{email}} desde el correo de tu cuenta, con el asunto “Account deletion”. Confirmamos que eres tú y luego eliminamos tu cuenta.",
  },
  erased: {
    title: "Qué se borra",
    intro: "Cuando eliminas tu cuenta, se anonimiza:",
    items: {
      login: "Tu correo y tu contraseña quedan inutilizables.",
      profile: "Se quitan tu número de teléfono, tus nombres, tu dirección de casa y tu foto.",
      saved:
        "Se borran tus direcciones guardadas y tus dispositivos, y tus solicitudes pierden su dirección y su ubicación en el mapa.",
      waitlist:
        "Se borran las inscripciones en la lista de espera hechas con tu cuenta, tu correo o tu teléfono.",
      typed:
        "Se reemplaza lo que escribiste en tus solicitudes y en tus mensajes a soporte, y también el texto de las notas de nuestro equipo sobre tus solicitudes.",
      chat: "Se borra el texto original de tus mensajes de chat.",
      requests:
        "Se cancelan las solicitudes que aún puedes dejar (abiertas, o aceptadas sin nada pagado).",
      pro: "Si eres Profesional, se borran la biografía, la foto, las zonas de servicio y los documentos de tu perfil.",
      sessions: "Se cierran todas tus sesiones.",
    },
  },
  kept: {
    title: "Qué se conserva, y por qué",
    body: "Se conservan los trabajos, pagos, reembolsos, transferencias, cancelaciones, disputas, reseñas, cotizaciones y el registro de auditoría: los necesitamos para nuestros registros, para los impuestos y para resolver disputas. En ellos, tu nombre aparece como “Usuario eliminado”. Guardan el identificador de tu cuenta y los montos, no tu nombre ni tus datos de contacto.",
    shared:
      "Las fotos adjuntas a trabajos y disputas se quedan con esos registros. Los mensajes de chat se quedan en la conversación para la otra persona, tal como los vio.",
  },
  after: {
    title: "Después de la eliminación",
    body: "Poco tiempo después de la solicitud, las tarjetas guardadas en tu cuenta se desvinculan de nuestro proveedor de pagos, para que no se les pueda volver a cobrar, y los archivos que subiste se borran del almacenamiento, salvo las fotos adjuntas a trabajos y disputas.",
  },
  dataOnly: {
    title: "Borrar tus datos sin cerrar tu cuenta",
    body: "No lo ofrecemos como una opción aparte. Para borrar tus datos, elimina tu cuenta.",
  },
  contact: {
    title: "Contacto",
    body: "Preguntas sobre la eliminación de tu cuenta o de tus datos: {{email}}.",
    entity:
      "Same Day Auto Group LLC, que opera como John Got It, Coral Springs, Florida, Estados Unidos.",
  },
  more: { title: "Más información" },
};
