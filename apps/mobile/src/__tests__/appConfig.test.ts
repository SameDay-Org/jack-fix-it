import appConfig from "../../app.config";
import { colors } from "../theme/tokens.json";

type Variant = "development" | "preview" | "production";

// Node's own modules, typed here as far as this file uses them (the app has no Node types).
// Jest runs from apps/mobile.
const { readFileSync } = jest.requireActual<{ readFileSync: (path: string) => Uint8Array }>("fs");
const { inflateSync } = jest.requireActual<{ inflateSync: (packed: Uint8Array) => Uint8Array }>(
  "zlib",
);
const { execFileSync } = jest.requireActual<{
  execFileSync: (file: string, args: string[], options: { stdio: "pipe" }) => unknown;
}>("child_process");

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

/** The options a config plugin receives. */
function pluginOptions(config: ReturnType<typeof configFor>, name: string): unknown {
  const entry = config.plugins?.find((plugin) => Array.isArray(plugin) && plugin[0] === name);
  return Array.isArray(entry) ? entry[1] : undefined;
}

/** The options the Stripe plugin receives: Apple Pay's merchant id goes in the iOS entitlements. */
const stripeOptions = (config: ReturnType<typeof configFor>): unknown =>
  pluginOptions(config, "@stripe/stripe-react-native");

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

describe("Android notification small icon (#842)", () => {
  const ICON = "./assets/notification-icon.png";
  const GENERATOR = "scripts/generate-notification-icon.mjs";
  // 24 dp at the densest screen (4 pixels per dp), with 2 dp of clear space above and below.
  const SIZE = 96;
  const CLEAR = 8;
  const RGBA = 6;

  /**
   * The icon's pixels, four bytes each, read without the generator's code: an 8-bit RGBA PNG
   * in one data chunk, every line stored unfiltered.
   */
  function iconPixels(): Uint8Array {
    const file = readFileSync(ICON);
    const view = new DataView(file.buffer, file.byteOffset, file.byteLength);
    const chunks: { kind: string; body: Uint8Array }[] = [];
    for (let at = 8; at < file.length;) {
      const length = view.getUint32(at);
      chunks.push({
        kind: String.fromCharCode(...file.subarray(at + 4, at + 8)),
        body: file.subarray(at + 8, at + 8 + length),
      });
      at += 12 + length;
    }
    expect(chunks.map((chunk) => chunk.kind)).toEqual(["IHDR", "IDAT", "IEND"]);
    const [header, data] = chunks.map((chunk) => chunk.body);
    const sizes = new DataView(header.buffer, header.byteOffset, header.byteLength);
    // Width, height, bits per channel, color type.
    expect([sizes.getUint32(0), sizes.getUint32(4), header[8], header[9]]).toEqual([
      SIZE,
      SIZE,
      8,
      RGBA,
    ]);

    const lines = inflateSync(data);
    const stride = SIZE * 4;
    expect(lines).toHaveLength(SIZE * (stride + 1));
    const pixels = new Uint8Array(SIZE * stride);
    for (let y = 0; y < SIZE; y += 1) {
      expect(lines[y * (stride + 1)]).toBe(0);
      pixels.set(lines.subarray(y * (stride + 1) + 1, (y + 1) * (stride + 1)), y * stride);
    }
    return pixels;
  }

  it.each(["development", "preview", "production"] as const)(
    "%s: pushes and the location-sharing notification carry the same small icon",
    (variant) => {
      const config = configFor(variant);

      // The accent is the brand's lime: Android turned navy into a bright blue on a dark drawer.
      expect(pluginOptions(config, "expo-notifications")).toEqual({
        icon: ICON,
        color: colors["green-500"],
        mode: "production",
      });
      // The sharing service shows the app's `notification_icon` when it has no icon of its own.
      // One of its own would be a second resource: Android then draws a generic icon on the
      // group it makes of a push and the sharing notification.
      const location = pluginOptions(config, "expo-location");
      expect(location).toMatchObject({ isAndroidForegroundServiceEnabled: true });
      expect(location).not.toHaveProperty("androidForegroundServiceIcon");
    },
  );

  it("the small icon is white on transparent, so Android draws the mark and not a square", () => {
    const pixels = iconPixels();
    const alphaAt = (x: number, y: number) => pixels[(y * SIZE + x) * 4 + 3];
    const count = (wanted: (alpha: number) => boolean) => {
      let found = 0;
      for (let index = 3; index < pixels.length; index += 4) if (wanted(pixels[index])) found += 1;
      return found;
    };

    // Android keeps only the opacity, and asks for white.
    for (let index = 0; index < pixels.length; index += 4) {
      expect([pixels[index], pixels[index + 1], pixels[index + 2]]).toEqual([255, 255, 255]);
    }
    // A mark with open space around it: solid somewhere, clear in most of the square.
    expect(count((alpha) => alpha === 255)).toBeGreaterThan(0);
    expect(count((alpha) => alpha === 0)).toBeGreaterThan((SIZE * SIZE) / 2);
    for (let x = 0; x < SIZE; x += 1) {
      for (let y = 0; y < CLEAR; y += 1) {
        expect([alphaAt(x, y), alphaAt(x, SIZE - 1 - y)]).toEqual([0, 0]);
      }
    }
    // The mark touches both edges of its 20 dp, and sits in the middle of the width.
    const columns = Array.from({ length: SIZE }, (_, x) => x).filter((x) =>
      Array.from({ length: SIZE }, (_, y) => alphaAt(x, y)).some((alpha) => alpha > 0),
    );
    const rows = Array.from({ length: SIZE }, (_, y) => y).filter((y) =>
      Array.from({ length: SIZE }, (_, x) => alphaAt(x, y)).some((alpha) => alpha > 0),
    );
    expect([rows[0], rows.at(-1)]).toEqual([CLEAR, SIZE - 1 - CLEAR]);
    expect(columns[0]).toBe(SIZE - 1 - (columns.at(-1) as number));
  });

  it("the committed small icon is the one the generator makes from the app icon", () => {
    expect(() => execFileSync("node", [GENERATOR, "--check"], { stdio: "pipe" })).not.toThrow();
  });
});
