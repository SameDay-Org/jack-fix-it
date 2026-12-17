import { Redirect } from "expo-router";
import { useCallback, useState } from "react";
import { useTranslation } from "react-i18next";

import { login, useSession } from "@/api";

import { CredentialsForm } from "./components/CredentialsForm";
import { useCredentialsForm, type Credentials } from "./useCredentialsForm";

/** Email and password; password reset arrives with its own flow (#27), so nothing points there yet. */
export function LoginScreen() {
  const { t } = useTranslation();
  const { status, user, onboardingUserId } = useSession();
  const [loggedIn, setLoggedIn] = useState(false);
  const form = useCredentialsForm(
    useCallback(async (credentials: Credentials) => {
      await login(credentials);
      setLoggedIn(true);
    }, []),
  );

  // An account that left its sign-up flow for Welcome (Back on the step after the account's) and
  // logs in again stays on its flow (the session keeps it), so the gate keeps this group: the flow
  // resumes where it was left (#292). Any other account opens the app through the gate.
  if (loggedIn && status === "signedIn" && user !== null && user.id === onboardingUserId) {
    return <Redirect href="/(auth)/sign-up" />;
  }

  return (
    <CredentialsForm
      testID="login-screen"
      title={t("login.title")}
      form={form}
      submitLabel={t("login.submit")}
      passwordAutofill={{ textContentType: "password", autoComplete: "current-password" }}
    />
  );
}
