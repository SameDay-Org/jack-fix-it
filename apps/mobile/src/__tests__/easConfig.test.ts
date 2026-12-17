import eas from "../../eas.json";

type Profile = { extends?: string; env?: Record<string, string> };

const profiles = eas.build as Record<string, Profile>;

const PRODUCTION_API = "https://api-production-d22c.up.railway.app";
const STAGING_API = "https://api-staging-development-aed6b584.up.railway.app";

/** A build profile's env as EAS resolves it: what it extends first, its own values on top. */
function envOf(name: string): Record<string, string> {
  const profile = profiles[name];
  if (profile === undefined) throw new Error(`eas.json has no build profile "${name}"`);
  return { ...(profile.extends === undefined ? {} : envOf(profile.extends)), ...profile.env };
}

/** Every string in the file that is a URL, wherever it sits. */
function urlsIn(value: unknown): string[] {
  if (typeof value === "string") return /^[a-z]+:\/\//i.test(value) ? [value] : [];
  if (value !== null && typeof value === "object") return Object.values(value).flatMap(urlsIn);
  return [];
}

describe("eas.json build profiles (#704: the API each build talks to)", () => {
  it("eas.json has no placeholder .invalid API URL in any build profile", () => {
    const urls = urlsIn(eas);
    expect(urls.length).toBeGreaterThan(0);
    for (const url of urls) expect(new URL(url).hostname).not.toMatch(/\.invalid$/);
    for (const name of Object.keys(profiles)) {
      const api = envOf(name).EXPO_PUBLIC_API_URL;
      if (api !== undefined) expect(new URL(api).hostname).not.toMatch(/\.invalid$/);
    }
  });

  it.each([
    ["production", PRODUCTION_API],
    ["development", STAGING_API],
    ["development-simulator", STAGING_API],
    ["preview", STAGING_API],
  ])("the %s build uses %s over https", (name, api) => {
    const env = envOf(name);

    expect(env.EXPO_PUBLIC_API_URL).toBe(api);
    expect(new URL(api).protocol).toBe("https:");
  });

  it("only the production build talks to the production API", () => {
    const onProduction = Object.keys(profiles).filter(
      (name) => envOf(name).EXPO_PUBLIC_API_URL === PRODUCTION_API,
    );

    expect(onProduction).toEqual(["production"]);
  });
});
