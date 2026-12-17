import { existsSync, readdirSync } from "fs";
import { join } from "path";

const MODULES = join(__dirname, "../../modules");

const localModules = readdirSync(MODULES, { withFileTypes: true })
  .filter((entry) => entry.isDirectory())
  .map((entry) => entry.name);

// EAS uploads the working tree through eas-cli's own ignore rules, where the root .gitignore's
// `ios/` wins over any exception in apps/mobile/.gitignore. A podspec under modules/<name>/ios/
// never reaches the build, so autolinking links nothing and the app has no native module (#597).
describe("local Expo modules (#597: the native code EAS uploads)", () => {
  it("finds the Live Activity module", () => {
    expect(localModules).toContain("live-activity");
  });

  it.each(localModules)("%s keeps no native code in an ios/ folder", (name) => {
    expect(existsSync(join(MODULES, name, "ios"))).toBe(false);
  });

  it("the Live Activity podspec sits in a top-level folder, where autolinking looks", () => {
    expect(existsSync(join(MODULES, "live-activity/apple/LiveActivity.podspec"))).toBe(true);
  });
});
