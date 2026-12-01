import type { DELETE_ACCOUNT_EN } from "./delete-account-en";

// The account deletion page in Spanish: the translation of delete-account-en.ts, with the same
// keys. The app's labels are the app's Spanish words ("Cuenta", "Eliminar cuenta"). The email
// subject stays the English one (DELETION_SUBJECT), the one support looks for.
export const DELETE_ACCOUNT_ES: typeof DELETE_ACCOUNT_EN = {
  title: "Elimina tu cuenta de John Got It",
  description:
    "Cómo eliminar tu cuenta de John Got It: los pasos en la app, o pídenoslo por correo.",
  intro: "Puedes eliminar tu cuenta de John Got It en la app.",
  steps: {
    title: "Elimina tu cuenta en la app",
    items: {
      open: "Abre la app de John Got It.",
      account: "Ve a la pestaña Cuenta.",
      choose: "Toca Eliminar cuenta, al final de la pestaña.",
      password: "Escribe tu contraseña actual.",
      confirm: "Toca el botón Eliminar cuenta para confirmar.",
    },
  },
  email: {
    title: "Pídenoslo por correo",
    body: "También puedes pedirnos por correo que eliminemos tu cuenta. Escribe a {{email}} con el asunto “{{subject}}”, e incluye el correo y el nombre completo de tu cuenta.",
  },
};
