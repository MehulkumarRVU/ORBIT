import { afterEach, describe, expect, it, vi } from "vitest";
import { orbitApi } from "../services/api";

function jsonResponse(payload: unknown, status = 200): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    text: async () => JSON.stringify(payload),
  } as Response;
}

afterEach(() => {
  orbitApi.setApiToken(null);
  vi.unstubAllGlobals();
  vi.unstubAllEnvs();
  vi.resetModules();
});

describe("ORBIT Desktop API Client", () => {
  it("uses VITE_ORBIT_API_BASE when configured", async () => {
    vi.stubEnv("VITE_ORBIT_API_BASE", "http://127.0.0.1:8123/api/v1/");
    vi.resetModules();
    const configuredApi = await import("../services/api");
    expect(configuredApi.API_BASE).toBe("http://127.0.0.1:8123/api/v1");
  });

  it("falls back to the local FastAPI v1 endpoint", async () => {
    vi.stubEnv("VITE_ORBIT_API_BASE", "");
    vi.resetModules();
    const defaultApi = await import("../services/api");
    expect(defaultApi.API_BASE).toBe("http://127.0.0.1:8000/api/v1");
  });

  it("builds SRT download URL cleanly", () => {
    expect(orbitApi.videoSrtUrl("abc-123")).toBe("http://127.0.0.1:8000/api/v1/video/projects/abc-123/srt");
  });

  it("sends the in-memory token as a Bearer header without persisting it", async () => {
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse({ mode: "active" }));
    vi.stubGlobal("fetch", fetchMock);
    orbitApi.setApiToken("runtime-secret");

    await orbitApi.securityStatus();

    const [, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(new Headers(init.headers).get("Authorization")).toBe("Bearer runtime-secret");
    orbitApi.setApiToken(null);
    await orbitApi.securityStatus();
    const [, unauthenticatedInit] = fetchMock.mock.calls[1] as [string, RequestInit];
    expect(new Headers(unauthenticatedInit.headers).has("Authorization")).toBe(false);
  });

  it("surfaces authentication failures with the backend status", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(jsonResponse({ detail: "Invalid token" }, 401)));

    await expect(orbitApi.securityStatus()).rejects.toMatchObject({
      name: "ApiError",
      status: 401,
      message: "Invalid token",
    });
  });

  it("sends the exact approval ID for tool and agent executions", async () => {
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse({ id: "result" }));
    vi.stubGlobal("fetch", fetchMock);

    await orbitApi.executeTool("launch_app", { app_name: "notepad" }, "approval-123");
    expect(JSON.parse((fetchMock.mock.calls[0] as [string, RequestInit])[1].body as string)).toEqual({
      tool_name: "launch_app",
      arguments: { app_name: "notepad" },
      approval_id: "approval-123",
    });

    await orbitApi.executeAgentTask("task-1", ["approval-123", "approval-456"]);
    expect(fetchMock.mock.calls[1][0]).toContain(
      "/agent/tasks/task-1/execute?approval_ids=approval-123&approval_ids=approval-456"
    );
  });
});
