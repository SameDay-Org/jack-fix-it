// The account deletion page (Google Play's deletion URL). Each statement matches what the API
// does (apps/api/app/modules/accounts: service.py, eraser.py, cleanup.py, errors.py), and the
// app steps match the in-app flow (D19). `{{email}}` is the support address (SUPPORT_EMAIL).
export const DELETE_ACCOUNT_EN = {
  title: "Delete your John Got It account",
  description:
    "How to delete your John Got It account and your data: the steps in the app, what is erased, what is kept and why, and how to ask us by email.",
  intro:
    "You can delete your John Got It account in the app at any time. This page explains how, what is erased, and what is kept and why.",
  steps: {
    title: "Delete your account in the app",
    items: {
      open: "Open the John Got It app.",
      account: "Go to Account.",
      choose: "Choose Delete account.",
      password: "Enter your current password.",
      confirm: "Confirm.",
    },
    after:
      "Your account is deleted as soon as you confirm, and you are signed out on every device. A deleted account cannot be restored.",
  },
  refused: {
    title: "When the app cannot delete your account yet",
    intro:
      "The app does not delete an account while something is still in progress. It shows you the reason:",
    items: {
      paymentInProgress: "A payment is still being made, a tip included.",
      activeJob: "A job is not finished yet.",
      openDispute: "A dispute is open.",
      refundPending: "A refund has not reached the card yet.",
      activeQuote: "As a Pro, you have a quote that is still open or being paid.",
      payoutPending: "As a Pro, a payout or a tip is still on its way to you.",
    },
    after: "Finish or cancel it, or wait until it is settled, then try again.",
  },
  noApp: {
    title: "If you cannot open the app",
    body: "Email {{email}} from the email address on your account, with the subject “Account deletion”. We confirm it is you, then delete your account.",
  },
  erased: {
    title: "What is erased",
    intro: "When you delete your account, it is anonymised:",
    items: {
      login: "Your email and password are made unusable.",
      profile: "Your phone number, names, home address and photo are removed.",
      saved:
        "Your saved addresses and devices are erased, and your requests lose their street address and map location.",
      waitlist: "The waitlist sign-ups made with your account, email or phone are erased.",
      typed:
        "What you typed in your requests and support messages is replaced, and so is the text of our team’s notes about your requests.",
      chat: "The original text of your chat messages is erased.",
      requests: "Requests you can still leave (open, or accepted with nothing paid) are cancelled.",
      pro: "If you are a Pro, your profile’s bio, photo, service areas and documents are erased.",
      sessions: "Every session is signed out.",
    },
  },
  kept: {
    title: "What is kept, and why",
    body: "Jobs, payments, refunds, transfers, cancellations, disputes, reviews, quotes and the audit log are kept: we need them for our records, for taxes and to handle disputes. In them, your name shows as “Deleted user”. They keep your account’s id and the amounts, not your name or contact details.",
    shared:
      "Photos attached to jobs and disputes stay with those records. Chat messages stay in the conversation for the other person, as they saw them.",
  },
  after: {
    title: "After deletion",
    body: "Within a short time after the request, the cards saved on your account are detached from our payment provider, so they cannot be charged again, and the files you uploaded are deleted from storage, except the photos attached to jobs and disputes.",
  },
  dataOnly: {
    title: "Deleting your data without closing your account",
    body: "We do not offer this as a separate option. To delete your data, delete your account.",
  },
  contact: {
    title: "Contact",
    body: "Questions about deleting your account or your data: {{email}}.",
    entity:
      "Same Day Auto Group LLC, doing business as John Got It, Coral Springs, Florida, United States.",
  },
  more: { title: "Learn more" },
};
