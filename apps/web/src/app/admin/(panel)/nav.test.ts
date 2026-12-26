import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

import { navFor, type SectionId } from "./nav";
import { type Permission, PERMISSIONS } from "./permissions";

const sections = (...asked: Parameters<typeof navFor>) =>
  navFor(...asked).flatMap((group) => group.sections);
const ids = (...asked: Parameters<typeof navFor>) => sections(...asked).map(({ id }) => id);
/** What any of the staff may open. */
const OPEN: SectionId[] = ["home", "disputes", "kpis"];
const without = (left: SectionId[]) => left.filter((id) => !OPEN.includes(id));

describe("the sections someone may open (#726)", () => {
  it.each<[Permission, SectionId[]]>([
    ["manage_requests", ["queue", "followups"]],
    ["approve_pros", ["pros"]],
    ["review_documents", ["pros"]],
    ["support_chat", ["support"]],
    ["edit_pro_fee", []],
    ["resolve_disputes", []],
    ["financial_actions", []],
  ])("%s gives an agent %j, beside what any of the staff may open", (permission, given) => {
    expect(ids("agent", [])).toEqual(OPEN);
    expect(ids("agent", [permission]).filter((id) => OPEN.includes(id))).toEqual(OPEN);
    expect(without(ids("agent", [permission]))).toEqual(given);
  });

  it("are an admin's all, and an agent's with every permission all but the team's page", () => {
    const all = ids("admin", PERMISSIONS);
    expect(all).toContain("agents");
    expect(ids("agent", PERMISSIONS)).toEqual(all.filter((id) => id !== "agents"));
  });

  it("are the role's when the API can't say what they may do", () => {
    expect(ids("admin", null)).toEqual(ids("admin", PERMISSIONS));
    expect(ids("agent", null)).toEqual(ids("agent", PERMISSIONS));
  });

  /** What the API's document says of who may read what each section's page reads first. */
  it("ask for what the API's own route asks for (#724)", () => {
    const READS: Record<SectionId, string> = {
      home: "/v1/admin/home",
      queue: "/v1/admin/requests",
      followups: "/v1/admin/followups",
      pros: "/v1/admin/pros",
      support: "/v1/admin/support/tickets",
      disputes: "/v1/admin/disputes",
      agents: "/v1/admin/agents",
      kpis: "/v1/admin/metrics",
    };
    const file = new URL("../../../../../../packages/shared/openapi.json", import.meta.url);
    const { paths } = JSON.parse(readFileSync(fileURLToPath(file), "utf8")) as {
      paths: Record<string, { get: { responses: Record<string, { description: string }> } }>;
    };
    for (const { id, adminOnly, anyOf = [] } of sections("admin", PERMISSIONS)) {
      const refusal = paths[READS[id]]!.get.responses["403"]!.description;
      const asks = /permission_required: an agent without ([a-z_ ]+)\./.exec(refusal)?.[1];
      expect(asks?.split(" or ") ?? [], id).toEqual([...anyOf]);
      // Said in other words, it would be missed above.
      expect(refusal.includes("permission_required"), id).toBe(anyOf.length > 0);
      expect(refusal.includes("only admins"), id).toBe(adminOnly === true);
    }
  });
});
