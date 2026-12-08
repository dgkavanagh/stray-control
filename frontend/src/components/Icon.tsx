import type { ReactNode } from "react";

// Line icons from the brand sheet: 16 x 16 grid, butt caps, mitred joins, outline only.
// Stroke scales with size (1.25 at 12px, 1.5 at 16px, 2 at 24px and up) and follows currentColor.
const PATHS = {
  "synced": <><circle cx="8" cy="8" r="6"/><path d="M5 8.2 7.2 10.4 11 5.8"/></>,
  "drifted": <><path d="M2 4H9.5V10"/><circle cx="9.5" cy="12.2" r="1.7" fill="currentColor" stroke="none"/></>,
  "added": <><rect x="2.25" y="2.25" width="11.5" height="11.5"/><path d="M8 5V11M5 8H11"/></>,
  "removed": <><rect x="2.25" y="2.25" width="11.5" height="11.5"/><path d="M5 8H11"/></>,
  "changed": <><path d="M8 1.8 14.2 8 8 14.2 1.8 8Z"/><circle cx="8" cy="8" r="1.1" fill="currentColor" stroke="none"/></>,
  "unknown": <><circle cx="8" cy="8" r="6" strokeDasharray="2.4 2.2"/><path d="M6.4 6.3C6.6 5.4 7.2 5 8 5 8.9 5 9.6 5.5 9.6 6.4 9.6 7.6 8 7.5 8 9"/><path d="M8 10.8V11.4"/></>,
  "search": <><circle cx="7" cy="7" r="4.5"/><path d="M10.5 10.5 14 14"/></>,
  "filter": <><path d="M2 3.5H14L9.5 9V13.5L6.5 12V9Z"/></>,
  "dashboard": <><rect x="2.25" y="2.25" width="4.5" height="6"/><rect x="9.25" y="2.25" width="4.5" height="3"/><rect x="9.25" y="8.25" width="4.5" height="5.5"/><rect x="2.25" y="11.25" width="4.5" height="2.5"/></>,
  "explorer": <><path d="M2 3.5H14M2 8H9M2 12.5H14"/><path d="M12 6.5V9.5" strokeWidth="0"/></>,
  "baseline": <><path d="M2 11.5H14"/><path d="M2 5H9"/><circle cx="12" cy="5" r="1.5"/></>,
  "scan": <><path d="M2 5V2H5M11 2H14V5M14 11V14H11M5 14H2V11"/><path d="M2 8H14"/></>,
  "device": <><rect x="2" y="3" width="12" height="8"/><path d="M5.5 13.5H10.5"/></>,
  "terminal": <><rect x="1.75" y="2.75" width="12.5" height="10.5"/><path d="M4.5 6 7 8.25 4.5 10.5M8.5 10.5H11.5"/></>,
  "book": <><path d="M2.5 3H7V13H2.5ZM9 3H13.5V13H9Z"/></>,
  "github": <><path d="M6 13.5V11.5C4 12 3.4 10.8 3 10M10 13.5V11.2C10 10.6 10.1 10.3 10.5 10 12.5 9.8 13.5 9 13.5 7 13.5 6.4 13.3 5.9 12.9 5.5 13.1 4.9 13.1 4.2 12.8 3.5 12.8 3.5 12.1 3.5 11 4.3 9.7 4 8.3 4 7 4.3 5.9 3.5 5.2 3.5 5.2 3.5 4.9 4.2 5.1 5 4.7 5.4 4.5 6 4.5 6.5 4.5 8.5 5.5 9.8 7.5 10 7.8 10.3 8 10.6 8 11.2V13.5"/></>,
  "copy": <><rect x="5.25" y="5.25" width="8.5" height="8.5"/><path d="M10.75 5.25V2.25H2.25V10.75H5.25"/></>,
  "external": <><path d="M7 3H3V13H13V9M9.5 2.5H13.5V6.5M13.5 2.5 7.5 8.5"/></>,
  "info": <><circle cx="8" cy="8" r="6"/><path d="M8 7.2V11M8 4.9V5.4"/></>,
  "warn": <><path d="M8 2 14.5 13.5H1.5Z"/><path d="M8 6.5V9.5M8 11.4V11.8"/></>,
  "error": <><path d="M5.2 1.75H10.8L14.25 5.2V10.8L10.8 14.25H5.2L1.75 10.8V5.2Z"/><path d="M8 4.8V8.6M8 10.6V11"/></>,
  "lock": <><rect x="3" y="7" width="10" height="6.5"/><path d="M5 7V4.5C5 3.1 6.3 2 8 2S11 3.1 11 4.5V7"/></>,
  "clock": <><circle cx="8" cy="8" r="6"/><path d="M8 4.5V8L10.5 9.5"/></>,
  "settings": <><path d="M2 4.5H14M2 11.5H14"/><circle cx="10" cy="4.5" r="1.75" fill="var(--sc-surface)"/><circle cx="6" cy="11.5" r="1.75" fill="var(--sc-surface)"/></>,
  "sort": <><path d="M5 3V13M2.5 10.5 5 13 7.5 10.5M11 13V3M8.5 5.5 11 3 13.5 5.5"/></>,
  "chevron-right": <><path d="M6 3 11 8 6 13"/></>,
  "chevron-down": <><path d="M3 6 8 11 13 6"/></>,
  "arrow-right": <><path d="M2 8H13M9 4 13 8 9 12"/></>,
  "check": <><path d="M3 8.5 6.5 12 13 4.5"/></>,
  "x": <><path d="M3.5 3.5 12.5 12.5M12.5 3.5 3.5 12.5"/></>,
} satisfies Record<string, ReactNode>;

export type IconName = keyof typeof PATHS;

export function Icon({ name, size = 16 }: { name: IconName; size?: number }) {
  const stroke = size <= 12 ? 1.25 : size >= 24 ? 2 : 1.5;
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 16 16"
      fill="none"
      stroke="currentColor"
      strokeWidth={stroke}
      strokeLinecap="butt"
      strokeLinejoin="miter"
      aria-hidden="true"
      focusable="false"
    >
      {PATHS[name]}
    </svg>
  );
}

/** The step-off symbol on its ink tile. The lime node is the only accent. */
export function Symbol({ size = 24 }: { size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 32 32" aria-hidden="true" focusable="false">
      <rect width="32" height="32" rx="7" fill="#1B1F1A" />
      <path d="M9 7.5H20V18.5" fill="none" stroke="#ECEFE7" strokeWidth="3" strokeLinecap="butt" strokeLinejoin="miter" />
      <circle cx="20" cy="22.3" r="3.8" fill="#BCD84C" />
    </svg>
  );
}

export function Wordmark() {
  return (
    <span className="wordmark">
      <Symbol />
      <span>stray control</span>
    </span>
  );
}
