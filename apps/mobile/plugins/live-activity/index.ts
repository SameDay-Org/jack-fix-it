import { withDangerousMod, withXcodeProject, type ConfigPlugin } from "expo/config-plugins";
import { copyFileSync, mkdirSync, readdirSync, writeFileSync } from "fs";
import { join } from "path";

/**
 * The iPhone Live Activity of the customer's ongoing job (#597), as a widget extension target.
 * No Expo module fits: expo-widgets keeps its own ActivityKit content state (`{name, props}`),
 * while the API's APNs updates send ours (`LiveUpdate.as_content_state`, #596). So this plugin:
 *
 * - turns Live Activities on in the app (`NSSupportsLiveActivities`);
 * - copies the extension's Swift sources from `targets/job-live/` into `ios/JobLive/`, with two
 *   files written from the app's own sources: its words (`JobLiveCopy.swift`, from the catalogs'
 *   `liveActivity` keys, EN and ES) and its colors (`JobLiveTheme.swift`, from the tokens), and
 *   the extension's Info.plist at the app's version;
 * - adds the `JobLive` app extension target to the Xcode project, embedded in the app;
 * - declares the extension to EAS (`appExtensions`), which signs it with its own profile.
 *
 * The app side (start, update, end, push tokens) is the local module `modules/live-activity`.
 * A change here needs a new dev build.
 */

export const TARGET_NAME = "JobLive";
const SOURCES_DIR = join("targets", "job-live");
const EMBED_PHASE = "Embed Foundation Extensions";
const COPY_FILE = `${TARGET_NAME}Copy.swift`;
const THEME_FILE = `${TARGET_NAME}Theme.swift`;
const INFO_PLIST = "Info.plist";
// CFBundleVersion when the config sets no build number, as Expo's own prebuild writes it.
const DEFAULT_BUILD_NUMBER = "1";
// What an app extension embedded in an app may link (Xcode's own extension template).
const RUNPATH = "$(inherited) @executable_path/Frameworks @executable_path/../../Frameworks";
// The app target's settings the extension must share: the same devices, iOS and team.
const SHARED_SETTINGS = [
  "IPHONEOS_DEPLOYMENT_TARGET",
  "TARGETED_DEVICE_FAMILY",
  "DEVELOPMENT_TEAM",
  "SWIFT_VERSION",
] as const;

/** The catalogs' `liveActivity` keys of one language. */
export type LiveActivityCopy = {
  stage: Record<string, string>;
  eta: string;
  etaShort: string;
  etaUnknown: string;
  /** "{{miles}} mi away": the pro's distance on the way, in the live map's miles. */
  distance: string;
};

export type LiveActivityOptions = {
  /** Each language's words, the fallback language first. */
  copy: Record<string, LiveActivityCopy>;
  /** The theme's colors, by token name ("navy-900": "#01172E"). */
  colors: Record<string, string>;
};

const HEADER =
  "// Written at prebuild by plugins/live-activity: change its sources, not this file.";

/** A Swift string literal of `text`. */
const swiftString = (text: string): string =>
  `"${text.replace(/\\/g, "\\\\").replace(/"/g, '\\"').replace(/\n/g, "\\n")}"`;

/** The catalog entries as flat keys ("stage.on_the_way"), the way the widget looks them up. */
function flatten(entries: object, prefix = ""): [string, string][] {
  return Object.entries(entries).flatMap(([key, value]): [string, string][] => {
    if (typeof value === "string") return [[`${prefix}${key}`, value]];
    if (typeof value === "object" && value !== null) return flatten(value, `${prefix}${key}.`);
    throw new Error(`liveActivity.${prefix}${key} must be a string`);
  });
}

/** `JobLiveCopy.swift`: each language's words; an unknown language reads the first one. */
export function swiftCopySource(copy: Record<string, LiveActivityCopy>): string {
  const [fallback] = Object.keys(copy);
  if (fallback === undefined) throw new Error("The Live Activity needs the words of a language");
  const tables = Object.entries(copy).map(([language, words]) => {
    const entries = flatten(words).map(
      ([key, text]) => `      ${swiftString(key)}: ${swiftString(text)},`,
    );
    return [`    ${swiftString(language)}: [`, ...entries, "    ],"].join("\n");
  });
  return [
    HEADER,
    "",
    "/// The Live Activity's words, from the app's catalogs (`liveActivity` in src/i18n/locales).",
    "enum JobLiveCopy {",
    `  /// The words of \`language\`, or the fallback language's (${fallback}).`,
    "  static func strings(for language: String) -> [String: String] {",
    `    table[language] ?? table[${swiftString(fallback)}] ?? [:]`,
    "  }",
    "",
    "  private static let table: [String: [String: String]] = [",
    ...tables,
    "  ]",
    "}",
    "",
  ].join("\n");
}

/** A token name as a Swift name: "navy-900" is `navy900`, "receipt-seen" `receiptSeen`. */
const swiftName = (token: string): string =>
  token.replace(/-([a-z0-9])/g, (_, next: string) => next.toUpperCase());

/** `JobLiveTheme.swift`: the theme's colors, exactly as the tokens set them. */
export function swiftThemeSource(colors: Record<string, string>): string {
  const lines = Object.entries(colors).map(([token, hex]) => {
    const match = /^#([0-9a-f]{2})([0-9a-f]{2})([0-9a-f]{2})$/i.exec(hex);
    if (match === null) throw new Error(`Token ${token} is not a #RRGGBB color: ${hex}`);
    const [red, green, blue] = match.slice(1).map((pair) => `0x${pair.toUpperCase()} / 255.0`);
    return `  static let ${swiftName(token)} = Color(red: ${red}, green: ${green}, blue: ${blue})`;
  });
  return [
    HEADER,
    "",
    "import SwiftUI",
    "",
    "/// The app's colors, from src/theme/tokens.json.",
    "enum JobLiveTheme {",
    ...lines,
    "}",
    "",
  ].join("\n");
}

const xml = (text: string): string =>
  text.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");

/** The extension's Info.plist: a WidgetKit extension at the app's version and build number. */
export function extensionInfoPlist(version: string, buildNumber: string): string {
  const entries: [string, string][] = [
    ["CFBundleDevelopmentRegion", "$(DEVELOPMENT_LANGUAGE)"],
    ["CFBundleDisplayName", TARGET_NAME],
    ["CFBundleExecutable", "$(EXECUTABLE_NAME)"],
    ["CFBundleIdentifier", "$(PRODUCT_BUNDLE_IDENTIFIER)"],
    ["CFBundleInfoDictionaryVersion", "6.0"],
    ["CFBundleName", "$(PRODUCT_NAME)"],
    ["CFBundlePackageType", "$(PRODUCT_BUNDLE_PACKAGE_TYPE)"],
    ["CFBundleShortVersionString", version],
    ["CFBundleVersion", buildNumber],
  ];
  return [
    '<?xml version="1.0" encoding="UTF-8"?>',
    '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">',
    '<plist version="1.0">',
    "<dict>",
    ...entries.map(([key, value]) => `  <key>${key}</key>\n  <string>${xml(value)}</string>`),
    "  <key>NSExtension</key>",
    "  <dict>",
    "    <key>NSExtensionPointIdentifier</key>",
    "    <string>com.apple.widgetkit-extension</string>",
    "  </dict>",
    "</dict>",
    "</plist>",
    "",
  ].join("\n");
}

/** The extension's Swift sources in `targets/job-live/`, in a stable order. */
const swiftSources = (projectRoot: string): string[] =>
  readdirSync(join(projectRoot, SOURCES_DIR))
    .filter((file) => file.endsWith(".swift"))
    .sort();

const withExtensionFiles: ConfigPlugin<LiveActivityOptions> = (config, options) =>
  withDangerousMod(config, [
    "ios",
    (mod) => {
      const { projectRoot, platformProjectRoot } = mod.modRequest;
      const from = join(projectRoot, SOURCES_DIR);
      const to = join(platformProjectRoot, TARGET_NAME);
      mkdirSync(to, { recursive: true });
      for (const file of swiftSources(projectRoot)) copyFileSync(join(from, file), join(to, file));
      writeFileSync(join(to, COPY_FILE), swiftCopySource(options.copy));
      writeFileSync(join(to, THEME_FILE), swiftThemeSource(options.colors));
      const buildNumber = mod.ios?.buildNumber ?? DEFAULT_BUILD_NUMBER;
      writeFileSync(join(to, INFO_PLIST), extensionInfoPlist(mod.version ?? "", buildNumber));
      return Promise.resolve(mod);
    },
  ]);

type BuildSettings = Record<string, unknown>;
type ProjectObjects = Record<string, Record<string, unknown> | undefined>;
/** A target's reference to one of its build phases. */
type PhaseRef = { value: string; comment: string };

/** The app target's Release settings that the extension shares (`SHARED_SETTINGS`). */
function sharedSettings(objects: ProjectObjects, configurationListId: string): BuildSettings {
  const list = objects.XCConfigurationList?.[configurationListId] as
    { buildConfigurations: { value: string; comment: string }[] } | undefined;
  const release = list?.buildConfigurations.find((entry) => entry.comment === "Release");
  const configuration = release
    ? (objects.XCBuildConfiguration?.[release.value] as
        { buildSettings: BuildSettings } | undefined)
    : undefined;
  const settings = configuration?.buildSettings ?? {};
  return Object.fromEntries(
    SHARED_SETTINGS.filter((key) => settings[key] !== undefined).map((key) => [key, settings[key]]),
  );
}

const quoted = (value: string): string => `"${value}"`;

const withExtensionTarget: ConfigPlugin<{ bundleIdentifier: string }> = (
  config,
  { bundleIdentifier },
) =>
  withXcodeProject(config, (mod) => {
    const project = mod.modResults;
    // A prebuild without --clean finds the target from the last one (null when there is none) and
    // leaves it as it is: a file added to targets/job-live since needs `expo prebuild --clean`
    // (EAS always prebuilds clean).
    if (project.pbxTargetByName(TARGET_NAME)) return mod;
    const objects = project.hash.project.objects as unknown as ProjectObjects;
    const app = project.getFirstTarget();
    const sources = [...swiftSources(mod.modRequest.projectRoot), COPY_FILE, THEME_FILE];

    const buildSettings: BuildSettings = {
      ...sharedSettings(objects, app.firstTarget.buildConfigurationList),
      PRODUCT_NAME: quoted("$(TARGET_NAME)"),
      PRODUCT_BUNDLE_IDENTIFIER: quoted(bundleIdentifier),
      INFOPLIST_FILE: quoted(`${TARGET_NAME}/${INFO_PLIST}`),
      GENERATE_INFOPLIST_FILE: "NO",
      APPLICATION_EXTENSION_API_ONLY: "YES",
      SKIP_INSTALL: "YES",
      CLANG_ENABLE_MODULES: "YES",
      LD_RUNPATH_SEARCH_PATHS: quoted(RUNPATH),
    };
    const configurations = project.addXCConfigurationList(
      ["Debug", "Release"].map((name) => ({
        name,
        isa: "XCBuildConfiguration",
        buildSettings: { ...buildSettings },
      })),
      "Release",
      `Build configuration list for PBXNativeTarget "${TARGET_NAME}"`,
    );

    const product = project.addProductFile(TARGET_NAME, {
      basename: `${TARGET_NAME}.appex`,
      group: EMBED_PHASE,
      explicitFileType: "wrapper.app-extension",
      settings: { ATTRIBUTES: ["RemoveHeadersOnCopy"] },
      includeInIndex: 0,
      path: `${TARGET_NAME}.appex`,
      sourceTree: "BUILT_PRODUCTS_DIR",
    }) as { uuid: string; fileRef: string; basename: string; sourceTree: string };

    const targetId = project.generateUuid();
    const target = {
      uuid: targetId,
      pbxNativeTarget: {
        isa: "PBXNativeTarget",
        name: TARGET_NAME,
        productName: TARGET_NAME,
        productReference: product.fileRef,
        productType: quoted("com.apple.product-type.app-extension"),
        buildConfigurationList: configurations.uuid,
        buildPhases: [],
        buildRules: [],
        dependencies: [],
      },
    };
    project.addToPbxNativeTargetSection(target);
    project.addToPbxProjectSection(target);

    // The app builds the extension first (sections a template without one lacks).
    objects.PBXTargetDependency ??= {};
    objects.PBXContainerItemProxy ??= {};
    project.addTargetDependency(app.uuid, [targetId]);

    project.addBuildPhase(
      sources,
      "PBXSourcesBuildPhase",
      "Sources",
      targetId,
      "app_extension",
      "",
    );
    project.addBuildPhase(
      [],
      "PBXFrameworksBuildPhase",
      "Frameworks",
      targetId,
      "app_extension",
      "",
    );
    project.addBuildPhase([], "PBXResourcesBuildPhase", "Resources", targetId, "app_extension", "");

    // The app carries the built extension in its PlugIns folder.
    const embed = project.addBuildPhase(
      [],
      "PBXCopyFilesBuildPhase",
      EMBED_PHASE,
      app.uuid,
      "app_extension",
      "",
    );
    embed.buildPhase.files.push({
      value: product.uuid,
      comment: `${product.basename} in ${EMBED_PHASE}`,
    });
    project.addToPbxBuildFileSection(product);
    // Right after the app's Resources, ahead of its script phases: an embed phase after "Bundle
    // React Native code and images" (a script with no declared outputs) can make Xcode report a
    // build cycle.
    const phases = app.firstTarget.buildPhases as PhaseRef[];
    const [embedRef] = phases.splice(
      phases.findIndex((phase) => phase.value === embed.uuid),
      1,
    );
    const resources = phases.findIndex((phase) => phase.comment === "Resources");
    phases.splice(resources === -1 ? phases.length : resources + 1, 0, embedRef);

    const group = project.addPbxGroup([...sources, INFO_PLIST], TARGET_NAME, TARGET_NAME);
    const mainGroup = project.getFirstProject().firstProject.mainGroup;
    project.getPBXGroupByKey(mainGroup)?.children.push({ value: group.uuid, comment: TARGET_NAME });
    return mod;
  });

type AppExtension = { targetName: string; bundleIdentifier: string; entitlements: object };
type EasExtra = Record<string, unknown> & {
  build?: Record<string, unknown> & {
    experimental?: Record<string, unknown> & {
      ios?: Record<string, unknown> & { appExtensions?: AppExtension[] };
    };
  };
};

export const withJobLiveActivity: ConfigPlugin<LiveActivityOptions> = (config, options) => {
  const appId = config.ios?.bundleIdentifier;
  if (appId === undefined) throw new Error("The Live Activity needs ios.bundleIdentifier");
  const bundleIdentifier = `${appId}.${TARGET_NAME}`;
  const eas = config.extra?.eas as EasExtra | undefined;
  const experimental = eas?.build?.experimental;
  const others = (experimental?.ios?.appExtensions ?? []).filter(
    (extension) => extension.targetName !== TARGET_NAME,
  );
  // No entitlements: the activity's content and push updates go through ActivityKit itself.
  const extension: AppExtension = { targetName: TARGET_NAME, bundleIdentifier, entitlements: {} };
  const withLiveActivities = {
    ...config,
    ios: {
      ...config.ios,
      infoPlist: { ...config.ios?.infoPlist, NSSupportsLiveActivities: true },
    },
    extra: {
      ...config.extra,
      eas: {
        ...eas,
        build: {
          ...eas?.build,
          experimental: {
            ...experimental,
            ios: { ...experimental?.ios, appExtensions: [...others, extension] },
          },
        },
      },
    },
  };
  return withExtensionTarget(withExtensionFiles(withLiveActivities, options), {
    bundleIdentifier,
  });
};

export default withJobLiveActivity;
