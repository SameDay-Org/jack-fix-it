import { describe, expect, it } from "vitest";

import { getT } from "@/i18n/server";

import { ageText, cardLine, itemMeta, itemTitle } from "./copy";
import type { ShownCard } from "./home";
import { card, item, minutesAgo, NOW, PLUMBING } from "./home-test-helpers";

const now = NOW.getTime();
const en = await getT("en");
const es = await getT("es");

describe("a row's name (#778)", () => {
  it("says what and where for a request, with what it has when a fact is missing", () => {
    const title = (label: Parameters<typeof item>[1]) =>
      itemTitle("requests_waiting", item("r", label), en, "en");

    expect(title({ label: { category: PLUMBING, city: "Miami" } })).toBe("Plumbing in Miami");
    expect(title({ label: { category: PLUMBING } })).toBe("Plumbing");
    expect(title({ label: { city: "Miami" } })).toBe("Request in Miami");
    expect(title({})).toBe("Unclassified request");
    expect(
      itemTitle(
        "requests_waiting",
        item("r", { label: { category: PLUMBING, city: "Miami" } }),
        es,
        "es",
      ),
    ).toBe("Plomería en Miami");
  });

  it("falls back to the English name, then the slug, of a category with no name in the language", () => {
    const only = { ...PLUMBING, names: { en: "Plumbing" } };
    const none = { ...PLUMBING, names: {} };
    expect(itemTitle("requests_waiting", item("r", { label: { category: only } }), es, "es")).toBe(
      "Plumbing",
    );
    expect(itemTitle("requests_waiting", item("r", { label: { category: none } }), en, "en")).toBe(
      "plumbing",
    );
  });

  it("names the request of a follow-up and of a dispute by its code", () => {
    const coded = item("f", { label: { request_code: "JFX-7Q2M" } });
    expect(itemTitle("followups_due", coded, en, "en")).toBe("Follow-up on JFX-7Q2M");
    expect(itemTitle("disputes_open", coded, es, "es")).toBe("Disputa de JFX-7Q2M");
    expect(itemTitle("followups_due", item("f"), en, "en")).toBe("Follow-up");
    expect(itemTitle("disputes_open", item("d"), en, "en")).toBe("Dispute");
  });

  it("names a pro by first name and trade, and a document by its kind and its pro", () => {
    const pro = item("p", { label: { first_name: "Dana", category: PLUMBING } });
    expect(itemTitle("pros_pending", pro, en, "en")).toBe("Dana, Plumbing");
    expect(itemTitle("pros_pending", item("p", { label: { first_name: "Dana" } }), en, "en")).toBe(
      "Dana",
    );
    expect(itemTitle("pros_pending", item("p", { label: { category: PLUMBING } }), en, "en")).toBe(
      "New pro, Plumbing",
    );
    expect(itemTitle("pros_pending", item("p"), es, "es")).toBe("Profesional nuevo");

    const doc = item("d", { label: { first_name: "Dana", document_type: "insurance" } });
    expect(itemTitle("documents_review", doc, en, "en")).toBe("Insurance from Dana");
    expect(itemTitle("documents_review", doc, es, "es")).toMatch(/ de Dana$/);
    expect(itemTitle("documents_review", item("d"), en, "en")).toBe("Document");
  });

  it("names a ticket by its topic", () => {
    const ticket = item("t", { label: { topic: "payment" } });
    expect(itemTitle("support_open", ticket, en, "en")).toBe(en("admin.support.topic.payment"));
    expect(itemTitle("support_open", item("t"), en, "en")).toBe("Support ticket");
  });

  it("shows a first name whole, as text, whatever it holds (#790, Vault N3)", () => {
    const odd = "Ana-María 305-555-0142 <b>x</b> ".repeat(4).trim();
    expect(itemTitle("pros_pending", item("p", { label: { first_name: odd } }), en, "en")).toBe(
      odd,
    );
  });
});

describe("the times on the board (#778)", () => {
  it("say a length in the reader's language, with its plural", () => {
    expect(ageText({ unit: "now", count: 0 }, en)).toBe("under a minute");
    expect(ageText({ unit: "minutes", count: 23 }, en)).toBe("23 min");
    expect(ageText({ unit: "hours", count: 3 }, es)).toBe("3 h");
    expect(ageText({ unit: "days", count: 1 }, en)).toBe("1 day");
    expect(ageText({ unit: "days", count: 2 }, en)).toBe("2 days");
    expect(ageText({ unit: "days", count: 1 }, es)).toBe("1 día");
    expect(ageText({ unit: "days", count: 3 }, es)).toBe("3 días");
  });

  it("say how long ago a row arrived", () => {
    expect(itemMeta("requests_waiting", item("r", { created_at: minutesAgo(12) }), now, en)).toBe(
      "12 min ago",
    );
    expect(itemMeta("support_open", item("t", { created_at: minutesAgo(0) }), now, es)).toBe(
      "Ahora mismo",
    );
    expect(itemMeta("disputes_open", item("d", { created_at: minutesAgo(180) }), now, es)).toBe(
      "hace 3 h",
    );
  });

  it("say who holds a request that nobody can work, when the API can name them (#945)", () => {
    const held = (first_name: string | null) =>
      item("r", { created_at: minutesAgo(180), label: { first_name, category: PLUMBING } });
    expect(itemTitle("requests_unattended", held("Dana"), en, "en")).toBe("Plumbing");
    expect(itemMeta("requests_unattended", held("Dana"), now, en)).toBe("Held by Dana · 3 h ago");
    expect(itemMeta("requests_unattended", held("Dana"), now, es)).toBe("La tiene Dana · hace 3 h");
    expect(itemMeta("requests_unattended", held(null), now, en)).toBe("3 h ago");
    // On the other cards the name is the person's own: they hold nothing.
    for (const key of ["pros_pending", "documents_review", "support_open"] as const)
      expect(itemMeta(key, held("Dana"), now, en)).toBe("3 h ago");
  });

  it("say when a follow-up is due, before and after", () => {
    const due = (minutes: number) => item("f", { due_at: minutesAgo(minutes) });
    expect(itemMeta("followups_due", due(180), now, en)).toBe("Due 3 h ago");
    expect(itemMeta("followups_due", due(-20), now, en)).toBe("Due in 20 min");
    expect(itemMeta("followups_due", due(0), now, es)).toBe("Vence ahora");
  });

  it("say how long a card's oldest row has waited, or how overdue the first follow-up is", () => {
    const waiting = card("requests_waiting", {
      count: 3,
      oldest_at: minutesAgo(23),
    }) as ShownCard;
    expect(cardLine(waiting, now, en)).toBe("Waiting longest: 23 min");
    expect(cardLine(waiting, now, es)).toBe("Espera más larga: 23 min");

    const followups = (minutes: number) =>
      card("followups_due", { count: 1, oldest_at: minutesAgo(minutes) }) as ShownCard;
    expect(cardLine(followups(120), now, en)).toBe("Most overdue: 2 h");
    expect(cardLine(followups(-45), now, en)).toBe("Next due in 45 min");
    expect(cardLine(followups(0), now, en)).toBe("Due now");
  });

  it("say nothing under an empty card", () => {
    expect(cardLine(card("support_open") as ShownCard, now, en)).toBeNull();
  });
});

describe("a count's words (#778)", () => {
  it("take the singular, the plural and Spanish's form for a million", () => {
    const unit = "admin.home.card.requests_waiting.unit" as const;
    expect(en(unit, { count: 1 })).toBe("request waiting");
    expect(en(unit, { count: 7 })).toBe("requests waiting");
    expect(es(unit, { count: 1 })).toBe("solicitud en espera");
    expect(es(unit, { count: 7 })).toBe("solicitudes en espera");
    expect(es(unit, { count: 1_000_000 })).toBe("solicitudes en espera");
    expect(es("admin.home.age.days", { count: 1_000_000 })).toBe("1000000 días");
  });

  it("have a sentence of their own for nothing", () => {
    expect(en("admin.home.summary", { count: 0 })).toBe("Nothing needs you right now.");
    expect(en("admin.home.summary", { count: 1 })).toBe("1 thing needs you.");
    expect(en("admin.home.summary", { count: 7 })).toBe("7 things need you.");
    expect(es("admin.home.summary", { count: 0 })).toBe("Nada te necesita ahora mismo.");
    expect(es("admin.home.summary", { count: 1_000_000 })).toBe("1000000 cosas te necesitan.");
  });
});
