// The account deletion page (Google Play's deletion URL): the steps in the app (the in-app flow,
// #641, named by the app's own labels: the Account tab, the Delete account row, the current
// password, the Delete account button), then how to ask by email. `{{email}}` is SUPPORT_EMAIL
// and `{{subject}}` is DELETION_SUBJECT (features/legal/delete-account-page.tsx).
export const DELETE_ACCOUNT_EN = {
  title: "Delete your John Got It account",
  description: "How to delete your John Got It account: the steps in the app, or ask us by email.",
  intro: "You can delete your John Got It account in the app.",
  steps: {
    title: "Delete your account in the app",
    items: {
      open: "Open the John Got It app.",
      account: "Go to the Account tab.",
      choose: "Tap Delete account, at the bottom of the tab.",
      password: "Enter your current password.",
      confirm: "Tap the Delete account button to confirm.",
    },
  },
  email: {
    title: "Ask us by email",
    body: "You can also ask us to delete your account by email. Write to {{email}} with the subject “{{subject}}”, and include the email address and the full name on your account.",
  },
};
