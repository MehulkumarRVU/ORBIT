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

  it("surfaces a disconnected backend and recovers on a later successful request", async () => {
    const dispatchEvent = vi.fn();
    vi.stubGlobal("window", { dispatchEvent });
    const fetchMock = vi
      .fn()
      .mockRejectedValueOnce(new TypeError("Failed to fetch"))
      .mockResolvedValueOnce(jsonResponse({ status: "healthy" }));
    vi.stubGlobal("fetch", fetchMock);

    await expect(orbitApi.health()).rejects.toMatchObject({ name: "ApiError", status: null });
    await expect(orbitApi.health()).resolves.toEqual({ status: "healthy" });

    expect(dispatchEvent).toHaveBeenCalledTimes(1);
  });

  it("reports response body transport errors but keeps body-read cancellation quiet", async () => {
    const dispatchEvent = vi.fn();
    vi.stubGlobal("window", { dispatchEvent });
    vi.stubGlobal(
      "fetch",
      vi
        .fn()
        .mockResolvedValueOnce({ ok: true, status: 200, text: () => Promise.reject(new TypeError("stream closed")) })
        .mockImplementationOnce((_url: string, init?: RequestInit) =>
          Promise.resolve({
            ok: true,
            status: 200,
            text: () =>
              new Promise<string>((_resolve, reject) => {
                init?.signal?.addEventListener("abort", () => reject(new DOMException("Aborted", "AbortError")));
              }),
          } as Response)
        )
    );

    await expect(orbitApi.health()).rejects.toMatchObject({ name: "ApiError", status: 200 });
    const controller = new AbortController();
    const pending = orbitApi.sendChat({ message: "cancel" }, controller.signal);
    await new Promise((resolve) => setTimeout(resolve, 0));
    controller.abort();
    await expect(pending).rejects.toMatchObject({ name: "AbortError" });

    expect(dispatchEvent).toHaveBeenCalledTimes(1);
  });

  it("cancels an in-flight chat request without reporting a backend outage", async () => {
    const fetchMock = vi.fn((_url: string, init?: RequestInit) =>
      new Promise<Response>((_resolve, reject) => {
        init?.signal?.addEventListener("abort", () => reject(new DOMException("Aborted", "AbortError")));
      })
    );
    vi.stubGlobal("fetch", fetchMock);
    const controller = new AbortController();
    const request = orbitApi.sendChat({ message: "hello", is_private: true }, controller.signal);
    controller.abort();
    await expect(request).rejects.toMatchObject({ name: "AbortError" });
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

  it("keeps plan approval separate from idempotent execution admission", async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(jsonResponse({ id: "approval-1", status: "approved" }))
      .mockResolvedValueOnce(jsonResponse({ id: "job-1", state: "queued" }));
    vi.stubGlobal("fetch", fetchMock);

    await orbitApi.decideDecompositionPlan("task-1", "f".repeat(64), "approve");
    const [decisionUrl, decisionInit] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(decisionUrl).toContain("/agent/tasks/task-1/decomposition/decision");
    expect(JSON.parse(decisionInit.body as string)).toEqual({
      plan_fingerprint: "f".repeat(64),
      decision: "approve",
    });

    await orbitApi.createAgentExecutionJob("task-1", "orbit-plan-task-1-fingerprint");
    const [jobUrl, jobInit] = fetchMock.mock.calls[1] as [string, RequestInit];
    expect(jobUrl).toContain("/jobs");
    expect(new Headers(jobInit.headers).get("Idempotency-Key")).toBe("orbit-plan-task-1-fingerprint");
    expect(JSON.parse(jobInit.body as string)).toEqual({ task_id: "task-1", approval_ids: [] });
  });

  it("loads plan execution progress through the owner-scoped status route", async () => {
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse({ orchestration_status: "running" }));
    vi.stubGlobal("fetch", fetchMock);

    await orbitApi.getAgentPlanExecutionStatus("task/1");

    expect(fetchMock.mock.calls[0][0]).toContain(
      "/agent/tasks/task%2F1/decomposition/status"
    );
    expect((fetchMock.mock.calls[0] as [string, RequestInit])[1].method).toBeUndefined();
  });

  it("creates a revision proposal without approving or admitting it", async () => {
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse({ id: "revision-task" }));
    vi.stubGlobal("fetch", fetchMock);
    await orbitApi.proposeAgentPlanRevision(
      "source/1",
      "f".repeat(64),
      "replan-source-1-request",
      "The second subtask failed."
    );

    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toContain("/agent/tasks/source%2F1/decomposition/replan");
    expect(init.method).toBe("POST");
    expect(JSON.parse(init.body as string)).toEqual({
      plan_fingerprint: "f".repeat(64),
      request_key: "replan-source-1-request",
      reason: "The second subtask failed.",
    });
  });

  it("keeps failure assessment, explicit recovery approval, and admission separate", async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(jsonResponse({ id: "recovery-1", status: "proposed" }))
      .mockResolvedValueOnce(jsonResponse([{ id: "recovery-1", status: "proposed" }]))
      .mockResolvedValueOnce(jsonResponse({ id: "recovery-1", status: "approved" }))
      .mockResolvedValueOnce(jsonResponse({ id: "recovery-1", status: "admitted" }));
    vi.stubGlobal("fetch", fetchMock);

    await orbitApi.assessAgentFailure("task/1");
    expect(fetchMock.mock.calls[0][0]).toContain("/agent/tasks/task%2F1/recoveries/assess");
    expect((fetchMock.mock.calls[0] as [string, RequestInit])[1].method).toBe("POST");

    await orbitApi.getAgentFailureRecoveries("task/1");
    expect(fetchMock.mock.calls[1][0]).toContain("/agent/tasks/task%2F1/recoveries");

    await orbitApi.decideAgentFailureRecovery("recovery/1", "approve", "replan");
    const [decisionUrl, decisionInit] = fetchMock.mock.calls[2] as [string, RequestInit];
    expect(decisionUrl).toContain("/agent/recoveries/recovery%2F1/decision");
    expect(JSON.parse(decisionInit.body as string)).toEqual({
      decision: "approve",
      action: "replan",
    });

    await orbitApi.admitAgentFailureRecovery("recovery/1");
    expect(fetchMock.mock.calls[3][0]).toContain("/agent/recoveries/recovery%2F1/admit");
    expect((fetchMock.mock.calls[3] as [string, RequestInit])[1].method).toBe("POST");
  });

  it("uses scoped memory creation, revocation, and owner-authorized agent context routes", async () => {
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse([]));
    vi.stubGlobal("fetch", fetchMock);

    await orbitApi.createMemory({
      memory_type: "note",
      memory_scope: "agent",
      agent_id: "orbit.developer",
      source_task_id: null,
      content: "Local coding convention",
      tags: "coding",
      importance: 4,
      is_private: true,
    });
    expect(JSON.parse((fetchMock.mock.calls[0] as [string, RequestInit])[1].body as string)).toMatchObject({
      memory_scope: "agent",
      agent_id: "orbit.developer",
      source_task_id: null,
    });

    await orbitApi.revokeMemory("memory-1");
    expect(fetchMock.mock.calls[1][0]).toContain("/memory/memory-1/revoke");
    expect((fetchMock.mock.calls[1] as [string, RequestInit])[1].method).toBe("POST");

    await orbitApi.getAgentTaskMemoryContext("task/1");
    expect(fetchMock.mock.calls[2][0]).toContain("/agent/tasks/task%2F1/memory-context");

    await orbitApi.createAgentMemoryShare({
      memory_id: "memory-1",
      recipient_agent_id: "orbit.researcher",
      permitted_scope: "planning_context",
      expires_at: "2030-01-01T00:00:00Z",
    });
    expect(fetchMock.mock.calls[3][0]).toContain("/memory/shares");
    expect(JSON.parse((fetchMock.mock.calls[3] as [string, RequestInit])[1].body as string)).toMatchObject({
      memory_id: "memory-1",
      recipient_agent_id: "orbit.researcher",
      permitted_scope: "planning_context",
    });

    await orbitApi.listAgentMemoryShares();
    expect(fetchMock.mock.calls[4][0]).toContain("/memory/shares");
    await orbitApi.revokeAgentMemoryShare("grant/1");
    expect(fetchMock.mock.calls[5][0]).toContain("/memory/shares/grant%2F1/revoke");
  });
});
