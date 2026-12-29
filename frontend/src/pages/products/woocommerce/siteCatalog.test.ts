import {describe, expect, it, vi} from "vitest";
import {fetchSiteCatalog} from "./siteCatalog";
import {fetchWooProducts, fetchShopifyProducts} from "./wooCommerceProductsApi";
import type { WooProductRow } from "./wooCommerceProductTypes";

vi.mock("./wooCommerceProductsApi",()=>({fetchWooProducts:vi.fn(),fetchShopifyProducts:vi.fn()}));
function reader(prefix:string,total:number) {
  return async (query:URLSearchParams) => {
    const size=Number(query.get("page_size"));
    const offset=(Number(query.get("page"))-1)*size;
    const items=Array.from({length:total},(_,i)=>({id:prefix+i} as WooProductRow)).slice(offset,offset+size);
    return {items,total,summary:{all:total},brands:[],stores:[]};
  };
}
const signal=new AbortController().signal;
describe("independent site table",()=>{
  it.each([[12,2],[3,19],[0,20],[8,8],[26,0],[14,9]])("paginates %i Woo and %i Shopify rows once each", async (w,s)=>{
    vi.mocked(fetchWooProducts).mockImplementation(reader("w",w));
    vi.mocked(fetchShopifyProducts).mockImplementation(reader("s",s));
    const ids:string[]=[];
    for(let page=1;page<=Math.ceil((w+s)/5);page++){
      const data=await fetchSiteCatalog("all",new URLSearchParams({page:String(page),page_size:"5"}),signal);
      expect(data.summary.all).toBe(w+s);
      expect(data.items).toHaveLength(Math.min(5,w+s-ids.length));
      ids.push(...data.items.map(r=>r.id));
    }
    expect(new Set(ids).size).toBe(w+s);
    if(w && s) expect(ids.slice(0,2)).toEqual(["w0","s0"]);
  });
  it("keeps Woo accessible if Shopify fails",async()=>{
    vi.mocked(fetchWooProducts).mockImplementation(reader("w",12));
    vi.mocked(fetchShopifyProducts).mockRejectedValue(new Error());
    const data=await fetchSiteCatalog("all",new URLSearchParams("page=2&page_size=5"),signal);
    expect(data.items[0].id).toBe("w5");
    expect(data.warning).toContain("Shopify");
  });
});

it("forwards brand and link filters to both platforms",async()=>{
  vi.mocked(fetchWooProducts).mockImplementation(reader("w",1));
  vi.mocked(fetchShopifyProducts).mockImplementation(reader("s",1));
  const query=new URLSearchParams("page=1&page_size=5&brand=HIJUNMI&link_status=linked");
  const data=await fetchSiteCatalog("all",query,signal);
  expect(data.items.map(row=>row.id)).toEqual(["w0","s0"]);
  expect(vi.mocked(fetchShopifyProducts).mock.calls.at(-1)?.[0].toString()).toBe(query.toString());
});
