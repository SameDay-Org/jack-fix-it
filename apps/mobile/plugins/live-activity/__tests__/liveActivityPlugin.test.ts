import type { ExpoConfig } from "expo/config";

import appConfig from "../../../app.config";
import en from "../../../src/i18n/locales/en.json";
import es from "../../../src/i18n/locales/es.json";
import { colors } from "../../../src/theme/tokens.json";
import withLiveActivityPlugin, {
  extensionInfoPlist,
  swiftCopySource,
  swiftThemeSource,
  TARGET_NAME,
  type LiveActivityCopy,
} from "../index";

const OPTIONS = { copy: { en: en.liveActivity, es: es.liveActivity }, colors };
const base = (overrides: Partial<ExpoConfig> = {}): ExpoConfig => ({
  name: "John Got It",
  slug: "jack-fix-it",
  version: "0.1.0",
  ios: { bundleIdentifier: "com.jackfixit.app" },
  ...overrides,
});

describe("the widget's words (JobLiveCopy.swift)", () => {
  it("carries every language's catalog words under the keys the widget looks up", () => {
    const source = swiftCopySource(OPTIONS.copy);

    expect(source).toContain('"stage.on_the_way": "On the way",');
    expect(source).toContain('"stage.done_waiting_confirm": "Terminado, listo para confirmar",');
    expect(source).toContain('"eta": "Arriving in {{minutes}} min",');
    expect(source).toContain('"eta": "Llega en {{minutes}} min",');
    expect(source).toContain('"etaUnknown": "Your pro is on the way",');
    expect(source).toContain('"etaUnknown": "Tu profesional va en camino",');
    expect(source).toContain('"distance": "{{miles}} mi away",');
    expect(source).toContain('"distance": "a {{miles}} mi",');
    // A language the app is not written in reads English, the catalog listed first.
    expect(source).toContain('table[language] ?? table["en"] ?? [:]');
  });

  it("writes the words as Swift string literals, whatever characters they hold", () => {
    const tricky: LiveActivityCopy = {
      ...en.liveActivity,
      etaUnknown: 'Say "hi"\\ to\nyour pro',
    };

    expect(swiftCopySource({ en: tricky })).toContain(
      '"etaUnknown": "Say \\"hi\\"\\\\ to\\nyour pro",',
    );
  });

  it("needs at least one language", () => {
    expect(() => swiftCopySource({})).toThrow("needs the words of a language");
  });
});

describe("the widget's colors (JobLiveTheme.swift)", () => {
  it("is every token color, channel for channel", () => {
    const source = swiftThemeSource(colors);

    expect(source).toContain(
      "static let navy900 = Color(red: 0x01 / 255.0, green: 0x17 / 255.0, blue: 0x2E / 255.0)",
    );
    expect(source).toContain("static let receiptSeen = Color(");
    expect(source.match(/static let /g)).toHaveLength(Object.keys(colors).length);
  });

  it("refuses a token that is not a #RRGGBB color", () => {
    expect(() => swiftThemeSource({ "navy-900": "navy" })).toThrow("not a #RRGGBB color");
  });
});

describe("the extension's Info.plist", () => {
  it("is a WidgetKit extension at the app's version and build number", () => {
    const plist = extensionInfoPlist("0.1.0", "42");

    expect(plist).toContain(
      "<key>NSExtensionPointIdentifier</key>\n    <string>com.apple.widgetkit-extension</string>",
    );
    expect(plist).toContain("<key>CFBundleShortVersionString</key>\n  <string>0.1.0</string>");
    expect(plist).toContain("<key>CFBundleVersion</key>\n  <string>42</string>");
    expect(extensionInfoPlist("1.0 <beta> & co", "1")).toContain("1.0 &lt;beta&gt; &amp; co");
  });
});

describe("withJobLiveActivity", () => {
  it("turns Live Activities on and declares the JobLive extension to EAS", () => {
    const config = withLiveActivityPlugin(base(), OPTIONS);

    expect(config.ios?.infoPlist?.NSSupportsLiveActivities).toBe(true);
    expect(config.extra?.eas).toEqual({
      build: {
        experimental: {
          ios: {
            appExtensions: [
              {
                targetName: TARGET_NAME,
                bundleIdentifier: "com.jackfixit.app.JobLive",
                entitlements: {},
              },
            ],
          },
        },
      },
    });
  });

  it("keeps what the config already holds, and never lists the extension twice", () => {
    const other = { targetName: "Other", bundleIdentifier: "com.jackfixit.app.Other" };
    const config = withLiveActivityPlugin(
      withLiveActivityPlugin(
        base({
          ios: { bundleIdentifier: "com.jackfixit.app", infoPlist: { UIFoo: "bar" } },
          extra: {
            appleMerchantId: "merchant.com.jackfixit.app",
            eas: {
              projectId: "project",
              build: { experimental: { ios: { appExtensions: [other] } } },
            },
          },
        }),
        OPTIONS,
      ),
      OPTIONS,
    );

    expect(config.ios?.infoPlist).toEqual({ UIFoo: "bar", NSSupportsLiveActivities: true });
    expect(config.extra?.appleMerchantId).toBe("merchant.com.jackfixit.app");
    expect(config.extra?.eas.projectId).toBe("project");
    expect(
      config.extra?.eas.build.experimental.ios.appExtensions.map(
        (extension: { targetName: string }) => extension.targetName,
      ),
    ).toEqual(["Other", TARGET_NAME]);
  });

  it("needs the app's bundle identifier", () => {
    expect(() => withLiveActivityPlugin(base({ ios: {} }), OPTIONS)).toThrow(
      "ios.bundleIdentifier",
    );
  });
});

describe("the app's config", () => {
  it("lists the plugin with both catalogs' words and the theme's colors", () => {
    const config = appConfig({ config: {} } as Parameters<typeof appConfig>[0]);
    const entry = config.plugins?.find(
      (plugin) => Array.isArray(plugin) && plugin[0] === "./plugins/live-activity",
    );

    expect(entry).toEqual(["./plugins/live-activity", OPTIONS]);
    expect(Object.keys(es.liveActivity.stage)).toEqual(Object.keys(en.liveActivity.stage));
  });
});
