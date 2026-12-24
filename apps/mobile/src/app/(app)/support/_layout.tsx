import { Stack } from "expo-router";

import { ProOnly } from "@/features/pro-profile";

/** Live chat with the team: built for a pro only, anyone else is sent home (`ProOnly`). */
export default function SupportLayout() {
  return (
    <ProOnly>
      <Stack screenOptions={{ headerShown: false }} />
    </ProOnly>
  );
}
