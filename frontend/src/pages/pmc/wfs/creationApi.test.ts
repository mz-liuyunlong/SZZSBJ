import { describe, expect, test, vi } from "vitest";
import { BackendRequestError } from "@/api/backendApi";
import {
  creationError, operationRetryView, reconcileApplicable, ticketDeliveryView,
  type CreationOperation, type TicketRead,
} from "./creationApi";
import {
  CAPABILITY_MISSING_TEXT, capabilityReasonText, isUuid, mergeCapabilities, parseCapabilities, pendingError, retryBlockText,
} from "./pendingCreationApi";

vi.mock("@/api/backendApi", () => {
  class MockBackendRequestError extends Error {
    status: number;
    code?: string;
    kind: string;
    responseFormat = "json";
    constructor(status: number, code: string, _requestId?: string, kind?: string) {
      super(code);
      this.status = status;
      this.code = code;
      this.kind = kind ?? (status === 0 ? "network" : status === 401 ? "authentication" : status === 403 ? "authorization" : status === 503 ? "gateway" : status >= 500 ? "server" : "http");
    }
  }
  return { BackendRequestError: MockBackendRequestError, backendRequest: vi.fn(), backendDownload: vi.fn() };
});

const ticket = (overrides: Partial<TicketRead> = {}): TicketRead => ({
  id: "t1", number: 1, inbound_order_id: "PMC-A-20261225-001", state: "SUCCEEDED",
  allocation: { number: 1, boxes: 1, units: 10, ranges: [] }, shipments: [{ shipment_id: "S1", label_state: "READY", fc: "FC1", prints: 0 }],
  error_code: null, error_message: null, submissions: 1, polls: null, max_polls: null, next_poll_at: null,
  delivery_state: "ACCEPTED", retry_allowed: false, retry_block_code: null,
  ...overrides,
});
const op = (tickets: TicketRead[]): CreationOperation => ({
  id: "op1", order_id: "o1", state: "SUCCEEDED", created_at: "2026-12-25T03:00:00Z", created_by: "7", created_by_name: "运营", tickets,
});

describe("capabilities parsing", () => {
  test("UUID identity validation accepts canonical hex (case-insensitive) and rejects malformed/whitespace values", () => {
    expect(isUuid("20ad9f4b-a4ad-4383-b03d-76253bc5ca5a")).toBe(true);
    expect(isUuid("20AD9F4B-A4AD-4383-B03D-76253BC5CA5A")).toBe(true);
    expect(isUuid("bad")).toBe(false);
    expect(isUuid(" 20ad9f4b-a4ad-4383-b03d-76253bc5ca5a")).toBe(false);
    expect(isUuid("20ad9f4b-a4ad-4383-b03d-76253bc5ca5a ")).toBe(false);
    expect(isUuid("20ad9f4b-a4ad-4383-b03d-76253bc5ca5")).toBe(false);
    expect(isUuid("20ad9f4b-a4ad-4383-b03d-76253bc5ca5g")).toBe(false);
    expect(isUuid("")).toBe(false);
    expect(isUuid(null)).toBe(false);
    expect(isUuid(123)).toBe(false);
  });

  test("missing or malformed capabilities stay missing (never safely writable)", () => {
    expect(parseCapabilities(undefined)).toBeUndefined();
    expect(parseCapabilities({})).toBeUndefined();
    expect(parseCapabilities({ capabilities: null })).toBeUndefined();
    expect(parseCapabilities({ capabilities: { create: { enabled: "yes" } } })).toBeUndefined();
    expect(mergeCapabilities(undefined, { capabilities: {} })).toBeUndefined();
  });

  test("valid capabilities parse and merge per key without inventing missing keys", () => {
    const meta = { capabilities: { create: { enabled: true, reason_code: null }, labels: { enabled: false, reason_code: "WFS_WRITE_PAUSED" } } };
    expect(parseCapabilities(meta)).toEqual({
      create: { enabled: true, reason_code: null },
      labels: { enabled: false, reason_code: "WFS_WRITE_PAUSED" },
    });
    const merged = mergeCapabilities(meta, { capabilities: { reconcile: { enabled: true, reason_code: null } } });
    expect(merged?.reconcile).toEqual({ enabled: true, reason_code: null });
    expect(merged?.create?.enabled).toBe(true);
    expect(merged?.labels?.enabled).toBe(false);
  });

  test("capability reasons map known codes and fall back safely for unknown codes", () => {
    expect(capabilityReasonText("create", "WFS_WRITE_PAUSED")).toBe("当前已暂停创建货件/写入");
    expect(capabilityReasonText("create", "WFS_GATEWAY_UNAVAILABLE")).toBe("Walmart 公共网关暂不可用");
    expect(capabilityReasonText("reconcile", "WFS_READBACK_UNAVAILABLE")).toBe("货件回查任务尚未就绪/回查不可用");
    expect(capabilityReasonText("labels", "WFS_LABEL_UNAVAILABLE")).toBe("箱唛服务暂不可用，请稍后再试");
    expect(capabilityReasonText("create", "FORBIDDEN")).toBe("仅可预览，提交货件需要创建权限");
    expect(capabilityReasonText("reconcile", "FORBIDDEN")).toBe("没有立即回查权限");
    expect(capabilityReasonText("labels", "FORBIDDEN")).toBe("没有补取箱唛权限");
    expect(capabilityReasonText("labels", "WFS_REVIEW_REQUIRED")).toBe("执行版本需要复核，暂不能补取箱唛");
    expect(capabilityReasonText("create", "SOME_NEW_CODE")).toBe("当前已暂停创建货件，暂不能新建或再次创建");
    expect(capabilityReasonText("labels", "SOME_NEW_CODE")).toBe("当前暂不能补取箱唛，请稍后或联系管理员");
    expect(retryBlockText("WFS_RETRY_UNSAFE")).toBe("暂未确认原请求是否已发送，请先核实，禁止直接重试");
    expect(retryBlockText("SOME_NEW_CODE")).toBe("暂不可重试，请查看创建记录或人工核实");
    expect(CAPABILITY_MISSING_TEXT).toContain("后端未提供安全能力信息");
  });
});

describe("delivery state and retry policy", () => {
  test("missing delivery_state or retry_allowed is never authoritative nor retryable", () => {
    expect(ticketDeliveryView(ticket({ delivery_state: undefined })).authoritative).toBe(false);
    expect(ticketDeliveryView(ticket({ retry_allowed: undefined })).authoritative).toBe(false);
    expect(ticketDeliveryView(ticket({ delivery_state: "NOT_SENT_PROVEN", retry_allowed: undefined })).retryable).toBe(false);
    expect(operationRetryView(op([ticket({ delivery_state: undefined }), ticket({ id: "t2", number: 2 })])).retryableCount).toBe(0);
  });

  test("only NOT_SENT_PROVEN with retry_allowed=true is retryable; REJECTED/ACCEPTED/UNRESOLVED never are", () => {
    expect(ticketDeliveryView(ticket({ delivery_state: "NOT_SENT_PROVEN", retry_allowed: true })).retryable).toBe(true);
    expect(ticketDeliveryView(ticket({ delivery_state: "NOT_SENT_PROVEN", retry_allowed: false, retry_block_code: "WFS_RETRY_UNSAFE" })).retryText)
      .toContain("暂未确认原请求是否已发送");
    const rejectedAllowed = ticketDeliveryView(ticket({ delivery_state: "REJECTED", retry_allowed: true }));
    expect(rejectedAllowed.authoritative).toBe(true);
    expect(rejectedAllowed.retryable).toBe(false);
    expect(rejectedAllowed.retryText).toContain("已明确拒绝");
    expect(rejectedAllowed.retryText).toContain("禁止重试");
    const rejectedBlocked = ticketDeliveryView(ticket({ delivery_state: "REJECTED", retry_allowed: false, retry_block_code: "WFS_WRITE_PAUSED" }));
    expect(rejectedBlocked.retryable).toBe(false);
    expect(rejectedBlocked.retryText).toContain("已明确拒绝，禁止重试");
    expect(ticketDeliveryView(ticket({ delivery_state: "ACCEPTED", retry_allowed: true })).retryable).toBe(false);
    expect(ticketDeliveryView(ticket({ delivery_state: "ACCEPTED", retry_allowed: true })).retryText).toContain("禁止重建");
    expect(ticketDeliveryView(ticket({ delivery_state: "UNRESOLVED", retry_allowed: true })).retryable).toBe(false);
  });

  test("operation-level retry counts retryable tickets and refuses the whole batch when any ticket is unresolved", () => {
    const mixed = op([
      ticket({ id: "t1", number: 1, delivery_state: "NOT_SENT_PROVEN", retry_allowed: true }),
      ticket({ id: "t2", number: 2, delivery_state: "REJECTED", retry_allowed: true }),
      ticket({ id: "t3", number: 3, delivery_state: "ACCEPTED", retry_allowed: false }),
    ]);
    expect(operationRetryView(mixed)).toMatchObject({ authoritative: true, retryableCount: 1, hasUnresolved: false });

    const blocked = op([
      ticket({ id: "t1", number: 1, delivery_state: "NOT_SENT_PROVEN", retry_allowed: true }),
      ticket({ id: "t2", number: 2, delivery_state: "UNRESOLVED", retry_allowed: true }),
    ]);
    expect(operationRetryView(blocked)).toMatchObject({ authoritative: true, retryableCount: 0, hasUnresolved: true });
    expect(operationRetryView(blocked).blockReason).toContain("同批还有未决票");

    const rejectedOnly = op([ticket({ delivery_state: "REJECTED", retry_allowed: true, retry_block_code: "WFS_RETRY_UNSAFE" })]);
    expect(operationRetryView(rejectedOnly).retryableCount).toBe(0);
    expect(operationRetryView(rejectedOnly).blockReason).toContain("没有可重试的票");
  });

  test("reconcile applies to unresolved / already sent tickets, independent of create", () => {
    expect(reconcileApplicable(op([ticket({ delivery_state: "UNRESOLVED" })]))).toBe(true);
    expect(reconcileApplicable(op([ticket({ delivery_state: "ACCEPTED" })]))).toBe(true);
    expect(reconcileApplicable(op([ticket({ delivery_state: "NOT_SENT_PROVEN", retry_allowed: true })]))).toBe(false);
    expect(reconcileApplicable(op([ticket({ delivery_state: undefined })]))).toBe(false);
  });
});

describe("creationError action-aware mapping", () => {
  const err = (status: number, code = "") => new BackendRequestError(status, code);

  test("new WM-SSH-02 codes map to the approved messages", () => {
    expect(creationError(err(409, "WFS_NO_ELIGIBLE_BOXES"), "create")).toContain("没有可创建货件的箱子");
    expect(creationError(err(409, "WFS_RETRY_UNSAFE"), "retry")).toContain("禁止直接重试");
    expect(creationError(err(409, "WFS_STORE_MAPPING_AMBIGUOUS"), "create")).toContain("映射不唯一");
    expect(creationError(err(503, "WFS_WRITE_PAUSED"), "create")).toBe("当前已暂停创建货件/写入，请稍后再试");
    expect(creationError(err(503, "WFS_GATEWAY_UNAVAILABLE"), "create")).toContain("Walmart 公共网关暂不可用");
    expect(creationError(err(503, "WFS_READBACK_UNAVAILABLE"), "reconcile")).toContain("回查任务尚未就绪");
    expect(creationError(err(503, "WFS_LABEL_UNAVAILABLE"), "create")).toContain("箱唛获取失败");
    expect(creationError(err(503, "WFS_LABEL_UNAVAILABLE"), "labels")).toContain("箱唛服务暂不可用");
    expect(creationError(err(503, "WFS_EXECUTION_DISABLED"), "create")).toContain("功能还没打开");
    expect(creationError(err(503, "WFS_CREATION_TASK_NOT_READY"), "create")).toContain("创建结果拉取任务尚未就绪");
    expect(creationError(err(409, "WFS_SUBMITTING"), "retry")).toContain("不能重复提交");
    expect(creationError(err(409, "WFS_NOTHING_TO_RETRY"), "retry")).toContain("没有可重试");
    expect(creationError(err(409, "WFS_BOXES_OCCUPIED_OR_INVALID"), "create")).toContain("刷新后重新选择");
    expect(creationError(err(409, "WFS_BOXES_OCCUPIED_OR_INVALID"), "retry")).toContain("不能重试");
    expect(creationError(err(409, "WFS_CONFIRMATION_REQUIRED"), "create")).toContain("确认信息");
    expect(creationError(err(503, "WFS_STORE_NOT_ENABLED"), "preview")).toContain("还没开通");
    expect(creationError(err(503, "WFS_STORE_NOT_MAPPED"), "create")).toContain("还没配置 Walmart 通道");
    expect(creationError(err(409, "WFS_PLATFORM_REJECTED"), "create")).toContain("拒绝了本次创建");
    expect(creationError(err(503, "WFS_STORE_SERVER_SSH_FAILED"), "create")).toContain("先回查货件状态");
    expect(creationError(err(503, "WFS_STORE_SERVER_ROUTE_OFF"), "create")).toContain("公共网关未启用");
    expect(creationError(err(409, "STORE_OR_TEST_MIXED"), "create")).toContain("同一家店铺");
    expect(creationError(err(409, "ALLOCATION_PREVIEW_CHANGED"), "create")).toContain("分票结果已变化");
    expect(creationError(err(409, "BOX_VERSION_CHANGED"), "create")).toContain("装箱版本已变化");
  });

  test("403 messages depend on action and never claim missing create permission for other actions", () => {
    expect(creationError(err(403), "create")).toContain("创建 WFS 货件");
    expect(creationError(err(403), "preview")).toContain("预览");
    expect(creationError(err(403), "retry")).toContain("重试");
    expect(creationError(err(403), "reconcile")).toContain("回查");
    expect(creationError(err(403), "labels")).toContain("补取箱唛");
    expect(creationError(err(403), "download")).toContain("下载箱唛");
    expect(creationError(err(403), "print")).toContain("打印箱唛");
    expect(creationError(err(403), "list")).toContain("待创建货件");
    expect(creationError(err(403), "records")).toContain("创建记录");
    expect(creationError(err(403, "DATA_SCOPE_DENIED"), "create")).toContain("不在你的数据范围内");
    expect(creationError(err(403), "retry")).not.toContain("没有「创建 WFS 货件」权限");
    expect(creationError(err(403), "print")).not.toContain("没有「创建 WFS 货件」权限");
  });

  test("unknown codes and transport errors fall back by action without guessing fields", () => {
    expect(creationError(err(409, "SOME_NEW_CODE"), "create")).toContain("分票已变化");
    expect(creationError(err(409, "SOME_NEW_CODE"), "retry")).toContain("刷新创建记录");
    expect(creationError(err(404, "SOME_NEW_CODE"), "download")).toContain("箱唛不存在");
    expect(creationError(err(503, "SOME_NEW_CODE"), "reconcile")).toContain("回查服务暂不可用");
    expect(creationError(err(503, "SOME_NEW_CODE"), "labels")).toContain("箱唛服务暂不可用");
    expect(creationError(err(503, "SOME_NEW_CODE"), "print")).toContain("打印服务暂不可用");
    expect(creationError(new BackendRequestError(0, "REQUEST_TIMEOUT", undefined, "timeout"), "create")).toContain("切勿重复创建");
    expect(creationError(new BackendRequestError(0, "NETWORK_ERROR", undefined, "network"), "download")).toContain("网络异常");
    expect(creationError(new BackendRequestError(0, "NETWORK_ERROR", undefined, "network"), "records")).toContain("网络异常");
    expect(creationError(new Error("boom"), "reconcile")).toContain("回查请求未确认");
    expect(creationError(new Error("boom"), "labels")).toContain("补取箱唛结果未确认");
    expect(creationError(new Error("boom"), "preview")).toContain("分票预览失败");
  });

  test("pending list error keeps permission wording and maps 503", () => {
    expect(pendingError(new BackendRequestError(403, "FORBIDDEN"))).toContain("待创建货件");
    expect(pendingError(new BackendRequestError(403, "DATA_SCOPE_DENIED"))).toContain("来源账号或店铺数据权限");
    expect(pendingError(new BackendRequestError(503, "WFS_READBACK_UNAVAILABLE"))).toContain("服务暂不可用");
    expect(pendingError(new Error("offline"))).toContain("不会用示例数据代替");
  });
});
