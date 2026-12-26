import type { ReactNode } from "react";
import ManagementStatCards, {
  type ManagementStatCardItem,
} from "@/components/report-table/ManagementStatCards";
import type { ListingManagementSummary } from "@/pages/products/listingManagementApi";

export type ListingManagementSummaryCardKey =
  | "total"
  | "online"
  | "listing_exception"
  | "buybox"
  | "rating"
  | "resold"
  | "strike"
  | "archived";

interface ListingManagementSummaryCardsProps {
  summary: ListingManagementSummary;
  activeKey?: ListingManagementSummaryCardKey;
  onCardClick?: (key: ListingManagementSummaryCardKey) => void;
}

function ListingIcon() {
  return (
    <svg viewBox="0 0 24 24" aria-hidden="true">
      <rect x="5" y="4" width="14" height="16" rx="2" />
      <path d="M8 8h8M8 12h8M8 16h5" />
    </svg>
  );
}

function OnlineIcon() {
  return (
    <svg viewBox="0 0 24 24" aria-hidden="true">
      <path d="m5 12 4 4L19 6" />
    </svg>
  );
}

function ListingExceptionIcon() {
  return (
    <svg viewBox="0 0 24 24" aria-hidden="true">
      <circle cx="12" cy="12" r="8" />
      <path d="M12 7v6M12 16h.01" />
    </svg>
  );
}

function CartIcon() {
  return (
    <svg viewBox="0 0 24 24" aria-hidden="true">
      <path d="M4 5h2l2 10h9l2-7H7" />
      <circle cx="10" cy="19" r="1.5" />
      <circle cx="17" cy="19" r="1.5" />
    </svg>
  );
}

function RatingIcon() {
  return (
    <svg viewBox="0 0 24 24" aria-hidden="true">
      <path d="m12 4 2.3 4.7 5.2.8-3.8 3.7.9 5.2L12 16l-4.6 2.4.9-5.2-3.8-3.7 5.2-.8L12 4Z" />
    </svg>
  );
}

function ResoldIcon() {
  return (
    <svg viewBox="0 0 24 24" aria-hidden="true">
      <path d="M7 7h9l-2.5-2.5M17 17H8l2.5 2.5" />
      <path d="M17 7a6 6 0 0 1 1.5 4M7 17a6 6 0 0 1-1.5-4" />
    </svg>
  );
}

function StrikeIcon() {
  return (
    <svg viewBox="0 0 24 24" aria-hidden="true">
      <path d="M5 12h14" />
      <path d="M7 7h10M9 17h6" />
      <path d="M8 4h8a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2Z" />
    </svg>
  );
}

function ArchiveIcon() {
  return (
    <svg viewBox="0 0 24 24" aria-hidden="true">
      <rect x="3" y="4" width="18" height="5" rx="1.5" />
      <path d="M5 9v10h14V9M10 13h4" />
    </svg>
  );
}

const icon = (node: ReactNode) => node;

const cardsFromSummary = (
  summary: ListingManagementSummary,
): ManagementStatCardItem<ListingManagementSummaryCardKey>[] => [
  {
    key: "total",
    title: "Listing概览",
    ariaLabel: "Listing总数",
    subtitle: "当前未归档Listing",
    value: summary.total,
    tone: "normal",
    icon: icon(<ListingIcon />),
  },
  {
    key: "online",
    title: "在售商品",
    ariaLabel: "在售商品",
    subtitle: "当前正常在售数量",
    value: summary.online,
    tone: "success",
    icon: icon(<OnlineIcon />),
  },
  {
    key: "listing_exception",
    title: "Listing异常",
    ariaLabel: "Listing异常",
    subtitle: "无划线价 / 购物车异常 / 跟卖",
    value: summary.listingException ?? "—",
    tone: "danger",
    icon: icon(<ListingExceptionIcon />),
  },
  {
    key: "buybox",
    title: "购物车异常",
    ariaLabel: "购物车异常",
    subtitle: "购物车丢失或异常",
    value: summary.buyboxException,
    tone: "danger",
    icon: icon(<CartIcon />),
  },
  {
    key: "rating",
    title: "评分预警",
    ariaLabel: "评分预警",
    subtitle: "评分低于4.0分",
    value: summary.ratingWarning,
    tone: "warning",
    icon: icon(<RatingIcon />),
  },
  {
    key: "resold",
    title: "跟卖预警",
    ariaLabel: "跟卖预警",
    subtitle: "发现疑似跟卖商品",
    value: summary.resoldWarning,
    tone: "danger",
    icon: icon(<ResoldIcon />),
  },
  {
    key: "strike",
    title: "划线价异常",
    ariaLabel: "划线价异常",
    subtitle: "无划线价商品",
    value: summary.strikePriceException,
    tone: "warning",
    icon: icon(<StrikeIcon />),
  },
  {
    key: "archived",
    title: "已归档",
    ariaLabel: "已归档",
    subtitle: "已归档Listing数量",
    value: summary.archived ?? "—",
    tone: "normal",
    icon: icon(<ArchiveIcon />),
    accent: "#64748b",
    glow: "rgba(100, 116, 139, 0.08)",
  },
];

function ListingManagementSummaryCards({
  summary,
  activeKey = "total",
  onCardClick,
}: ListingManagementSummaryCardsProps) {
  return (
    <ManagementStatCards
      ariaLabel="Listing管理统计"
      className="listing-management__summary-cards"
      cards={cardsFromSummary(summary)}
      activeKey={activeKey}
      onCardClick={(key) => onCardClick?.(key)}
    />
  );
}

export default ListingManagementSummaryCards;
