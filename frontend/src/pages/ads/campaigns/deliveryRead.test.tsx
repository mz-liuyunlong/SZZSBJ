// @vitest-environment jsdom
import { cleanup, renderHook, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { backendRequest } from "@/api/backendApi";
import { campaignQuery, detailQuery, useDeliveryRead } from "./deliveryRead";
import type { AdsCampaign } from "./adsCampaignTypes";

vi.mock("@/api/backendApi", () => ({ backendRequest: vi.fn() }));
afterEach(() => { cleanup(); vi.resetAllMocks(); });
const range: [string, string] = ["2026-01-01","2026-01-02"];
const campaign = {campaignId: "21", sourceAccount: "primary", advertiserId: "8",
  type: "SP", storeId: "1"} as AdsCampaign;

it("passes all filters and IDs including multi-line search", () => {
  const path = campaignQuery({ accounts: ["A","B"], owners: ["甲","乙"], dateRange: range, adTypes: ["SP"],
    statuses: ["paused"], searchField: "campaignId", keyword: "21\n22" });
  const params = new URLSearchParams(path.split("?")[1]);
  expect(params.getAll("account")).toEqual(["A","B"]);
  expect(params.getAll("owner")).toEqual(["甲","乙"]);
  expect(params.get("keyword")).toBe("21\n22");
  const detail = detailQuery(campaign,"adGroups",range,"id","42");
  expect(detail).toContain("/21/adGroups?");
  for (const value of ["store_id=1","advertiser_id=8","source_account_ref=primary",
    "ad_type=SP","search=entityId","keyword=42"]) expect(detail).toContain(value);
  expect(detailQuery(campaign,"negatives",range,"name","")).toBe("");
  expect(detailQuery({...campaign,type:"SB"},"searchTerms",range,"name","")).toBe("");
});

it("does not substitute demo rows when a read fails", async () => {
  vi.mocked(backendRequest).mockRejectedValue(new Error("network"));
  const {result} = renderHook(() => useDeliveryRead("/list?x"));
  await waitFor(() => expect(result.current.notice).toContain("失败"));
  expect(result.current.data).toBeUndefined();
});

it("does not allow a delayed response to cross accounts", async () => {
  const api=vi.mocked(backendRequest);
  const response=(id:string)=>({success:true,error:null,request_id:"1",meta:{},
    data:{items:[{id}],total:1,summary:{}}});
  let first!: (value:ReturnType<typeof response>)=>void;
  api.mockImplementationOnce(() => new Promise(resolve => {first=resolve;}))
    .mockResolvedValueOnce(response("new"));
  const {result,rerender}=renderHook((p:string)=>useDeliveryRead(p),{initialProps:"/a?x"});
  await waitFor(()=>expect(api).toHaveBeenCalledTimes(1));
  rerender("/b?x");
  await waitFor(()=>expect(result.current.data?.items[0].id).toBe("new"));
  first(response("old"));
  await Promise.resolve();
  expect(result.current.data?.items[0].id).toBe("new");
});

it("renders one campaign page without draining the remaining results", async () => {
  const api=vi.mocked(backendRequest);
  api.mockResolvedValueOnce({success:true,error:null,request_id:"1",meta:{},
    data:{items:[{id:"first"}],total:5000,summary:{spend:100}}});
  const path="/api/ads/campaigns?start_date=2026-01-02&end_date=2026-01-02&page=1&page_size=25";
  const {result}=renderHook(()=>useDeliveryRead(path));
  await waitFor(()=>expect(result.current.data?.total).toBe(5000));
  expect(api).toHaveBeenCalledTimes(1);
  expect(api.mock.calls[0][0]).toBe(path);
});

it("keeps the SP budget and metrics visible when the owner lookup fails", async () => {
  const api=vi.mocked(backendRequest);
  api.mockRejectedValueOnce({status:503}).mockResolvedValueOnce({success:true,error:null,request_id:"a",meta:{},
    data:{items:[{id:"21",dailyBudget:30,spend:5}],total:1,summary:{},facets:{}}});
  const path="/api/ads/campaigns?start_date=2026-12-21&end_date=2026-12-27";
  const {result}=renderHook(()=>useDeliveryRead(path));
  await waitFor(()=>expect(result.current.notice).toContain("负责人"));
  expect(api.mock.calls[1][0]).toContain("include_owners=false");
  expect(result.current.loading).toBe(false);
  expect(result.current.data?.items[0]).toMatchObject({dailyBudget:30,spend:5});
});
