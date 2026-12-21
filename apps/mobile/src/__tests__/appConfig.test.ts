import appConfig from "../../app.config";

type Variant = "development" | "preview" | "production";

/** The config EAS builds for a variant, with APP_VARIANT set as eas.json sets it. */
function configFor(variant: Variant | undefined, factory: typeof appConfig = appConfig) {
  const before = process.env.APP_VARIANT;
  if (variant === undefined) delete process.env.APP_VARIANT;
  else process.env.APP_VARIANT = variant;
  try {
    return factory({ config: {} } as Parameters<typeof appConfig>[0]);
  } finally {
    if (before === undefined) delete process.env.APP_VARIANT;
    else process.env.APP_VARIANT = before;
  }
}

/** The options the Stripe plugin receives: Apple Pay's merchant id goes in the iOS entitlements. */
function stripeOptions(config: ReturnType<typeof configFor>): unknown {
  const entry = config.plugins?.find(
    (plugin) => Array.isArray(plugin) && plugin[0] === "@stripe/stripe-react-native",
  );
  return Array.isArray(entry) ? entry[1] : undefined;
}

/** The iOS permission strings each language's InfoPlist.strings receives. */
function iosPrompts(language: "en" | "es"): Record<string, string> {
  const locales = configFor("production").locales as Record<
    string,
    { ios: Record<string, string> }
  >;
  return locales[language].ios;
}

describe("app config (#600: the app is John Got It)", () => {
  it("app config name is John Got It with the dev suffix", () => {
    expect(configFor(undefined).name).toBe("John Got It (Dev)");
    expect(configFor("development").name).toBe("John Got It (Dev)");
    expect(configFor("preview").name).toBe("John Got It (Preview)");
    expect(configFor("production").name).toBe("John Got It");
  });

  it.each(["development", "preview", "production"] as const)(
    "slug, scheme, owner and EAS project are unchanged (%s)",
    (variant) => {
      const config = configFor(variant);

      expect(config.slug).toBe("jack-fix-it");
      expect(config.scheme).toBe("jackfixit");
      expect(config.owner).toBe("johngotitcom");
      expect(config.extra?.eas).toEqual({ projectId: "dc856055-5039-4f97-aeff-dc6aea84f8c0" });
    },
  );

  it.each([
    [undefined, "com.jackfixit.app.dev"],
    ["development", "com.jackfixit.app.dev"],
    ["preview", "com.jackfixit.app.preview"],
    ["production", "johngotit.app"],
  ] as const)(
    "android package per variant (%s): production is the Play Console's johngotit.app (#671)",
    (variant, androidPackage) => {
      expect(configFor(variant).android?.package).toBe(androidPackage);
    },
  );

  it.each([
    [undefined, "com.jackfixit.app.dev"],
    ["development", "com.jackfixit.app.dev"],
    ["preview", "com.jackfixit.app.preview"],
    ["production", "com.jackfixit.app"],
  ] as const)(
    "ios bundle identifier per variant (%s): unchanged, App Store Connect's (#671)",
    (variant, bundleIdentifier) => {
      expect(configFor(variant).ios?.bundleIdentifier).toBe(bundleIdentifier);
    },
  );

  it.each(["development", "preview", "production"] as const)(
    "apple merchant id is the iOS base id in every variant (%s)",
    (variant) => {
      const config = configFor(variant);

      expect(config.extra?.appleMerchantId).toBe("merchant.com.jackfixit.app");
      expect(stripeOptions(config)).toEqual({
        merchantIdentifier: "merchant.com.jackfixit.app",
        enableGooglePay: true,
        disableSPM: true,
      });
    },
  );

  it("an APPLE_MERCHANT_ID env var still overrides the apple merchant id", () => {
    const saved = process.env.APPLE_MERCHANT_ID;
    process.env.APPLE_MERCHANT_ID = "merchant.com.example.override";
    try {
      jest.isolateModules(() => {
        const { default: fresh } =
          jest.requireActual<typeof import("../../app.config")>("../../app.config");
        const config = configFor("production", fresh);

        expect(config.extra?.appleMerchantId).toBe("merchant.com.example.override");
        expect(stripeOptions(config)).toMatchObject({
          merchantIdentifier: "merchant.com.example.override",
        });
        expect(config.android?.package).toBe("johngotit.app");
        expect(config.ios?.bundleIdentifier).toBe("com.jackfixit.app");
      });
    } finally {
      if (saved === undefined) delete process.env.APPLE_MERCHANT_ID;
      else process.env.APPLE_MERCHANT_ID = saved;
    }
  });

  it.each([
    [undefined, "development"],
    ["development", "development"],
    ["preview", "preview"],
    ["production", "production"],
  ] as const)("gives the app its build's variant in extra (APP_VARIANT %s)", (env, variant) => {
    expect(configFor(env).extra?.appVariant).toBe(variant);
  });

  it.each(["development", "preview", "production"] as const)(
    "declares no non-exempt encryption in the iOS Info.plist (%s)",
    (variant) => {
      expect(configFor(variant).ios?.infoPlist).toEqual({
        CFBundleAllowMixedLocalizations: true,
        ITSAppUsesNonExemptEncryption: false,
      });
    },
  );

  it.each(["en", "es"] as const)("the %s iOS permission prompts name John, never Jack", (lang) => {
    const prompts = Object.values(iosPrompts(lang));

    expect(prompts).toHaveLength(4);
    for (const prompt of prompts) {
      expect(prompt).toMatch(/\bJohn\b/);
      expect(prompt).not.toMatch(/\bJack\b/);
    }
  });
});

describe("Android permissions of the capture block (#487)", () => {
  it.each(["development", "preview", "production"] as const)(
    "%s: no media permission, and the capture module keeps the one it needs to start",
    (variant) => {
      const blocked = configFor(variant).android?.blockedPermissions ?? [];
      // The module's screenshot listener is unused: the listing carries no media permission.
      expect(blocked).toContain("android.permission.READ_MEDIA_IMAGES");
      // Android 14+: the module registers its capture callback when created; blocked, the app
      // fails at start (found on a device build, see the PR's evidence).
      expect(blocked).not.toContain("android.permission.DETECT_SCREEN_CAPTURE");
    },
  );
});
