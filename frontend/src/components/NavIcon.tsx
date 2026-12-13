import type { ReactNode } from "react";

const paths: Record<string, ReactNode> = {
  download: <path d="M12 3v12m-5-5 5 5 5-5M4 15v5h16v-5" />,
  upload: <path d="M12 15V3m-5 5 5-5 5 5M4 15v5h16v-5" />,
  external: <path d="M14 3h7v7M21 3 10 14M10 5H4v15h15v-6" />,
  list: <path d="M3 5h1m5 0h12M3 12h1m5 0h12M3 19h1m5 0h12" />,
  close: <path d="m5 5 14 14M19 5 5 19" />,
  play: <path fill="currentColor" stroke="none" d="M5 3v18l16-9z" />,
  stop: <rect x="5" y="5" width="14" height="14" rx="1" fill="currentColor" />,
  restart: <path d="M4 10a8.5 8.5 0 1 1 .5 6M4 4v6h6" />,
  user: <><circle cx="12" cy="7.5" r="4" /><path d="M4.5 21v-1.5A4.5 4.5 0 0 1 9 15h6a4.5 4.5 0 0 1 4.5 4.5V21" /></>,
  lock: <><rect x="4" y="10" width="16" height="11" rx="2.5" /><path d="M7.5 10V7a4.5 4.5 0 0 1 9 0v3M12 14.5v2" /></>,
  eye: <><path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12Z" /><circle cx="12" cy="12" r="3" /></>,
  eyeOff: <path d="m3 3 18 18M10 5.2c6.8-1.5 11 5 12 6.8a17 17 0 0 1-3 4M6.4 6.6A17 17 0 0 0 2 12s3.5 7 10 7c1.9 0 3.7-.6 5.2-1.6M10 10a3 3 0 0 0 4 4" />,
  arrow: <path d="M4 12h16m-7-7 7 7-7 7" />,
  check: <path d="m4 12 5 5L20 6" />,
  search: <><circle cx="10.5" cy="10.5" r="7" /><path d="m16 16 5 5" /></>,
  monitor: <><rect x="2" y="3" width="20" height="14" rx="2" /><path d="M12 17v4m-4 0h8" /></>,
  moon: <path d="M21 13A9 9 0 0 1 11 3a9 9 0 1 0 10 10Z" />,
  sun: <><circle cx="12" cy="12" r="4" /><path d="M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1.5 1.5m11 11L19 19M5 19l1.5-1.5m11-11L19 5" /></>,
  chevron: <path d="m6 9 6 6 6-6" />,
  server: <><rect x="3" y="4" width="18" height="7" rx="2" /><rect x="3" y="13" width="18" height="7" rx="2" /><path d="M7 7.5h.01" /><path d="M7 16.5h.01" /></>,
  grid: <><rect x="3" y="3" width="7" height="7" rx="1" /><rect x="14" y="3" width="7" height="7" rx="1" /><rect x="3" y="14" width="7" height="7" rx="1" /><rect x="14" y="14" width="7" height="7" rx="1" /></>,
  terminal: <><path d="m5 7 4 4-4 4" /><path d="M12 17h7" /></>,
  users: <><path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2" /><circle cx="9" cy="7" r="4" /><path d="M22 21v-2a4 4 0 0 0-3-3.87" /><path d="M16 3.13a4 4 0 0 1 0 7.75" /></>,
  blocks: <><rect x="3" y="3" width="7" height="7" rx="1" /><rect x="14" y="3" width="7" height="7" rx="1" /><rect x="8.5" y="14" width="7" height="7" rx="1" /></>,
  package: <><path d="m12 3 8 4.5v9L12 21l-8-4.5v-9L12 3Z" /><path d="m4.5 7.5 7.5 4 7.5-4" /><path d="M12 21v-9.5" /></>,
  clock: <><circle cx="12" cy="12" r="9" /><path d="M12 7v5l3 2" /></>,
  sliders: <><path d="M4 21v-7" /><path d="M4 10V3" /><path d="M12 21v-9" /><path d="M12 8V3" /><path d="M20 21v-5" /><path d="M20 12V3" /><path d="M1 14h6" /><path d="M9 8h6" /><path d="M17 16h6" /></>,
  folder: <><path d="M3 7a2 2 0 0 1 2-2h4l2 2.5h8a2 2 0 0 1 2 2V17a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2Z" /></>,
  leaf: <><path d="M20.5 3.5C12 3.5 5.7 7.1 5.2 13.5c-.2 2.8 1.9 5 4.7 4.8C16.3 17.8 20.5 11.5 20.5 3.5Z" /><path d="M4 21c2.2-4.5 5.4-7.5 10-10" /></>,
  history: <><path d="M3 12a9 9 0 1 0 3-6.7L3 8" /><path d="M3 4v4h4" /><path d="M12 8v4.5l3 1.5" /></>,
  shield: <><path d="M12 3l7 3v5.5c0 4.2-2.9 7.6-7 8.5-4.1-.9-7-4.3-7-8.5V6l7-3Z" /><path d="m9 12 2 2 4-4" /></>,
  pulse: <><path d="M3 12h4l2.5-7 5 14 2.5-7h4" /></>,
  help: <><circle cx="12" cy="12" r="9" /><path d="M9.8 9a2.3 2.3 0 1 1 3.6 1.9c-.9.6-1.4 1-1.4 2.1" /><path d="M12 17h.01" /></>,
};

export function NavIcon({ name }: { name: string }) {
  return <svg className="nav-icon" viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">{paths[name]}</svg>;
}
