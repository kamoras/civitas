import { afterEach, describe, expect, it, vi } from "vitest";

vi.mock("./MembersDirectory", () => ({ default: () => null }));

import MembersPage from "./page";

const params = (search: Record<string, string>) => ({ searchParams: Promise.resolve(search) });

afterEach(() => vi.unstubAllGlobals());

describe("/congress/members", () => {
  it("reads the branch the address asks for on the server and hands it to the directory", async () => {
    const fetch = vi.fn().mockResolvedValue({ ok: true, json: async () => [{ id: "s1" }] });
    vi.stubGlobal("fetch", fetch);
    const el = (await MembersPage(params({ branch: "senate", state: "OH" }))) as {
      props: { initial?: { key: string; data: unknown[] } };
    };
    expect(String(fetch.mock.calls[0][0])).toMatch(/\/api\/politicians\?branch=senate$/);
    expect(el.props.initial).toEqual({ key: "politicians:senate", data: [{ id: "s1" }] });
  });

  it("leaves the directory to read the list itself when the backend can't answer", async () => {
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new Error("down")));
    const el = (await MembersPage(params({}))) as { props: { initial?: unknown } };
    expect(el.props.initial).toBeUndefined();
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ ok: true, json: async () => ({}) }));
    const odd = (await MembersPage(params({}))) as { props: { initial?: unknown } };
    expect(odd.props.initial).toBeUndefined();
  });
});
