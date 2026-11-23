import i18n from "@/i18n";

import { expiryAt, msUntilExpiryChanges } from "../expiry";
import { formatDateTime, formatLocale, formatMinutes, formatMoney, formatRating } from "../format";
import { proName, quoteText } from "../quoteText";
import { NOW, quote } from "./helpers";

const MINUTE_MS = 60_000;
const t = i18n.t.bind(i18n);
const NBSP = "\u00A0";
/** No-break spaces read as spaces: the assertions below are about the words. */
const plain = (text: string) => text.replaceAll(NBSP, " ");

afterEach(async () => {
  await i18n.changeLanguage("en");
});

describe("format", () => {
  it("formats cents as USD in EN and ES", async () => {
    expect(formatMoney(18_050, "en-US")).toBe("$180.50");
    expect(formatMoney(12_000, "en-US")).toBe("$120");
    expect(formatMoney(5, "en-US")).toBe("$0.05");
    expect(formatMoney(123_456_789, "en-US")).toBe("$1,234,567.89");

    expect(formatMoney(18_050, "es")).toMatch(/^180,50\sUS\$$/);
    expect(formatMoney(12_000, "es")).toMatch(/^120\sUS\$$/);

    // The app's language picks the format when the device speaks another one.
    await i18n.changeLanguage("es");
    expect(formatLocale()).toBe("es");
    expect(formatMoney(18_050)).toMatch(/^180,50\sUS\$$/);
  });

  it("formats duration, rating and jobs (singular/plural) in EN and ES", async () => {
    expect(plain(t("quotes.duration", { span: formatMinutes(t, 45) }))).toBe("About 45 min");
    expect(plain(t("quotes.duration", { span: formatMinutes(t, 120) }))).toBe("About 2 h");
    expect(plain(t("quotes.duration", { span: formatMinutes(t, 90) }))).toBe("About 1 h 30 min");
    expect(formatRating("4.80", "en")).toBe("4.8");
    expect(formatRating(null, "en")).toBeNull();
    expect(t("quotes.jobs", { count: 1 })).toBe("1 job");
    expect(t("quotes.jobs", { count: 12 })).toBe("12 jobs");
    expect(t("quotes.jobs", { count: 0 })).toBe("0 jobs");
    expect(t("quotes.years", { count: 1 })).toBe("1 year of experience");
    expect(t("quotes.years", { count: 8 })).toBe("8 years of experience");

    await i18n.changeLanguage("es");
    expect(plain(t("quotes.duration", { span: formatMinutes(t, 120) }))).toBe("Aprox. 2 h");
    expect(plain(t("quotes.duration", { span: formatMinutes(t, 90) }))).toBe("Aprox. 1 h 30 min");
    expect(formatRating("4.80", "es")).toBe("4,8");
    expect(t("quotes.jobs", { count: 1 })).toBe("1 trabajo");
    expect(t("quotes.jobs", { count: 12 })).toBe("12 trabajos");
    expect(t("quotes.years", { count: 1 })).toBe("1 año de experiencia");
    expect(t("quotes.years", { count: 8 })).toBe("8 años de experiencia");
  });

  it("never breaks a line inside a span or a fact, only after a fact's dot", () => {
    expect(formatMinutes(t, 90)).toBe(`1${NBSP}h${NBSP}30${NBSP}min`);
    expect(quoteText(t, quote(1), "open", NOW, "en-US").stats).toBe(
      `★${NBSP}4.8${NBSP}· 12${NBSP}jobs${NBSP}· 8${NBSP}years${NBSP}of${NBSP}experience`,
    );
  });

  it("writes dates with weekday, month, day and time in the device's time zone", () => {
    const iso = "2026-10-30T15:00:00Z";
    const local = new Date(iso);

    expect(formatDateTime(iso, "en-US")).toMatch(
      /^[A-Z][a-z]{2}, [A-Z][a-z]{2} \d{1,2}, \d{1,2}:00\s[AP]M$/,
    );
    expect(formatDateTime(iso, "en-US")).toContain(`${local.getDate()},`);
    expect(formatDateTime(iso, "es")).toMatch(
      new RegExp(`^[a-zé]{3}, ${local.getDate()} [a-z]{3}, \\d{1,2}:00`),
    );
  });

  it("a null or blank name shows the neutral label, never an empty string", async () => {
    expect(proName(t, quote(1, { pro: { name: null } }))).toBe("Jack pro");
    expect(proName(t, quote(1, { pro: { name: "  " } }))).toBe("Jack pro");
    expect(proName(t, quote(1, { pro: { name: "María P." } }))).toBe("María P.");
    await i18n.changeLanguage("es");
    expect(proName(t, quote(1, { pro: { name: null } }))).toBe("Profesional de Jack");
  });

  // #592: a deleted pro's account sends no name and the flag.
  it("a deleted pro is 'Deleted user'; a false flag keeps the name or the neutral label", async () => {
    const deleted = quote(1, { pro: { name: null, pro_deleted: true } });
    expect(proName(t, deleted)).toBe("Deleted user");
    expect(proName(t, quote(1, { pro: { name: "María P.", pro_deleted: false } }))).toBe(
      "María P.",
    );
    expect(proName(t, quote(1, { pro: { name: null, pro_deleted: false } }))).toBe(
      proName(t, quote(1, { pro: { name: null } })),
    );
    await i18n.changeLanguage("es");
    expect(proName(t, deleted)).toBe("Usuario eliminado");
  });

  it("reads a card as one sentence: pro, verified, price, start and the rest", () => {
    const text = quoteText(t, quote(1, { amount_cents: 18_050 }), "open", NOW, "en-US");

    expect(plain(text.summary)).toMatch(
      /^Pro 1\., Verified by Jack Fix It, \$180\.50, Starts .+, About 2 h, Rated 4\.8, 12 jobs, 8 years of experience, Expires in 6 h$/,
    );
    expect(
      plain(quoteText(t, quote(2, { pro: { rating_avg: null } }), "open", NOW, "en-US").stats),
    ).toBe("New · 12 jobs · 8 years of experience");
  });
});

describe("expiry", () => {
  const expiresAt = new Date(NOW + 90 * MINUTE_MS).toISOString();

  it("counts down in whole minutes, rounded up, and expires at expires_at", () => {
    expect(expiryAt(expiresAt, NOW)).toEqual({ kind: "countdown", minutes: 90 });
    expect(expiryAt(expiresAt, NOW + 89 * MINUTE_MS + 1)).toEqual({
      kind: "countdown",
      minutes: 1,
    });
    expect(expiryAt(expiresAt, NOW + 90 * MINUTE_MS)).toEqual({ kind: "expired" });
    expect(expiryAt(new Date(NOW + 25 * 60 * MINUTE_MS).toISOString(), NOW)).toEqual({
      kind: "date",
    });
    expect(expiryAt(new Date(NOW + 24 * 60 * MINUTE_MS).toISOString(), NOW)).toEqual({
      kind: "countdown",
      minutes: 24 * 60,
    });
  });

  it("knows when the label changes next: each minute, the day boundary, never after expiry", () => {
    expect(msUntilExpiryChanges(expiresAt, NOW)).toBe(MINUTE_MS);
    expect(msUntilExpiryChanges(expiresAt, NOW + 30_000)).toBe(30_000);
    expect(msUntilExpiryChanges(expiresAt, NOW + 90 * MINUTE_MS)).toBeNull();
    const farOut = new Date(NOW + 30 * 60 * MINUTE_MS).toISOString();
    expect(msUntilExpiryChanges(farOut, NOW)).toBe(6 * 60 * MINUTE_MS);
  });
});
