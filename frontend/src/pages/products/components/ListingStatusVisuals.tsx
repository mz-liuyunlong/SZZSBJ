import "./ListingStatusCells.css";
import { stageTone } from "./listingStatusPalette";

export function ListingStageIcon({ stage }: { stage?: string | null }) {
  const tone = stageTone(stage);
  return (
    <svg className="listing-stage-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor"
      strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false">
      {tone === "test" ? <><path d="M9 3h6M10 3v7L4.8 19a1.5 1.5 0 0 0 1.3 2h11.8a1.5 1.5 0 0 0 1.3-2L14 10V3"/><path d="M8 15h8"/></>
        : tone === "launch-test" ? <><circle cx="12" cy="12" r="8"/><circle cx="12" cy="12" r="3"/><path d="M12 1v3m0 16v3M1 12h3m16 0h3"/></>
        : tone === "launch" ? <><path d="M12 16c-3.4 0-5-1.6-5-5C11 4 17 2 22 2c0 5-2 11-9 15z" fill="currentColor" stroke="none"/><circle cx="15.5" cy="8.5" r="2" fill="white" stroke="none"/><path d="m7 11-4 1-1 5 5-1m6 1-1 4-5 1 1-5" fill="currentColor" stroke="none"/><path d="M6 18 3 21" strokeWidth="2.5"/></>
        : tone === "rise" ? <path d="m3 18 6-6 4 4 8-10m-6 0h6v6"/>
        : tone === "stable" ? <><path d="m12 3 10 5-10 5L2 8z"/><path d="m2 12 10 5 10-5M2 16l10 5 10-5"/></>
        : tone === "decline" ? <path d="m3 6 6 6 4-4 8 10m-6 0h6v-6"/>
        : tone === "slow" ? <><path d="m3 7 9-4 9 4v10l-9 4-9-4zM3 7l9 4 9-4M12 11v10"/><path d="M6 15h3"/></>
        : tone === "stockout" ? <><path d="m12 2 9 5v6m-9 9-9-5V7l9-5M3 7l9 5 9-5M12 12v10M16 16l6 6m0-6-6 6"/></>
        : tone === "repair" ? <path d="M14.8 3.2a6 6 0 0 0-7.2 7.2L2.8 16.6a2.8 2.8 0 0 0 4 4l6.1-5.1a6 6 0 0 0 7.9-7.6l-4.2 4.2-3.5-1-1-3.5z" fill="currentColor" stroke="none"/>
        : tone === "clearance" ? <><path d="M3 13 13 3h8v8L11 21z"/><circle cx="17" cy="7" r="1.4" fill="currentColor" stroke="none"/></>
        : <><circle cx="12" cy="12" r="8"/><path d="M9 12h6"/></>}
    </svg>
  );
}
