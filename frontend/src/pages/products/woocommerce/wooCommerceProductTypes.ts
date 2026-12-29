/** Read model: product IDs are strings, not globally unique across stores. */
export interface WooProductRow {
  platform?: "shopify";
  variantId?: string;
  id: string;
  storeId: string;
  store: string;
  name: string;
  sku: string;
  brands: string[];
  images: number | null;
  imageUrl: string | null;
  points: string[];
  pointCount?: number;
  shortDescription?: string;
  longDescription?: string;
  descriptionTruncated?: boolean;
  descriptionLength: number;
  manageStock?: boolean | null;
  stockStatus: string;
  stockQuantity: number | null;
  price: string;
  /** Server-computed pricing action grant; absent means read-only. */
  canEditPrice?: boolean;
  regularPrice: string;
  currency: string | null;
  createdAt: string;
  listedAt: string | null;
  status: string;
  url: string;
  lastSyncedAt: string;
  linkReason?: "SHOPIFY_IDENTITY_REVIEW" | "SKU_EMPTY" | "SKU_NOT_FOUND_IN_LISTING" | "NO_OWN_BRAND_LISTING" | "WOO_BRAND_REVIEW" | "NOT_PUBLISHED_OR_NO_URL" | "SAME_SITE_ALREADY_LINKED" | "MATCH_PENDING" | null; // WOO_LINK_REASON_V1
  sources: { account: string; storeId: string; itemId: string; storeName: string; url: string; msku?: string | null; brand?: string | null; salePrice?: string | null; saleCurrency?: string | null; strikePrice?: string | null; strikeCurrency?: string | null }[]; /* WOO_LINKED_LISTING_FIELDS_V1 */
}
