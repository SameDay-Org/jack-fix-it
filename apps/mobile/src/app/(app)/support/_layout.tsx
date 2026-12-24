import { Stack } from "expo-router";

import { ProOnly } from "@/features/pro-profile";

// The conversations are always under one of them, even when a link opens it directly (#741).
export const unstable_settings = { anchor: "chats/index" };

/** Live chat with the team: built for a pro only, anyone else is sent home (`ProOnly`). */
export default function SupportLayout() {
  return (
    <ProOnly>
      <Stack screenOptions={{ headerShown: false }} />
    </ProOnly>
  );
}
