// Local inventory sprites keep catalog browsing independent of third-party image hosts.
const sprites = [
  { match: /essentials|teleport|warp|home|map|compass|waystone/, color: "#3b679d", shape: <>
    <path fill="#91b3d4" d="M5 2h6v1h2v2h1v6h-1v2h-2v1H5v-1H3v-2H2V5h1V3h2z"/>
    <path fill="#e0f8ff" d="M5 2h6v1H5v1H4v2H3v4H2V5h1V3h2z"/>
    <path fill="#192949" d="M6 4h4v1h2v2h1v3h-1v1h-2v1H6v-1H4v-1H3V7h1V5h2z"/>
    <path fill="#f94e52" d="M10 4h1v3h-1v2H7V7h1V6h1V5h1z"/>
    <path fill="#fff4df" d="M7 7h2v2H8v1H7v1H6v1H5V9h1V8h1z"/>
  </> },
  { match: /luck|perm|access|login|auth|vault|lock/, color: "#7952ad", shape: <>
    <path fill="#c77a23" d="M9 2h4v1h1v1h1v5h-2v1H9v1H8v1H7v1H6v2H2v-4h1v-1h1V9h1V8h1V7h1V4h1V3h1z"/>
    <path fill="#ffce3e" d="M9 2h4v1h1v5h-2v1H8v1H7v1H6v1H5v2H2v-3h1v-1h1V9h1V8h1V7h1V4h1V3h1z"/>
    <path fill="#fff6ae" d="M9 2h4v1H9v1H8v2H7V4h1V3h1zM6 7h2v1H6v1H5v1H4v1H3v-1h1V9h1V8h1z"/>
    <path fill="#6a397e" d="M10 4h2v2h-2z"/>
  </> },
  { match: /edit|build|chunk|terrain|worldgen|biome|grass|tree/, color: "#28715a", shape: <>
    <path fill="#925233" d="M2 5h12v7h-2v1h-2v1H6v-1H4v-1H2z"/>
    <path fill="#5c3628" d="M8 8h6v4h-2v1h-2v1H8z"/>
    <path fill="#cf8653" d="M3 9h1v2H3zm2 2h2v1H5zm1-2h1v1H6z"/>
    <path fill="#55af36" d="M2 4h12v4h-2v1h-2v1H6V9H4V8H2z"/>
    <path fill="#2f802c" d="M8 7h3V6h3v2h-2v1h-2v2H9v-1H8z"/>
    <path fill="#abe44f" d="M6 2h4v1h2v1h2v2h-3v1H9v1H7V7H5V6H2V4h2V3h2z"/>
    <path fill="#e3ff91" d="M6 2h3v1H6v1H4V3h2zM3 5h3v1H3z"/>
  </> },
  { match: /protect|guard|safe|claim|secure|anti|grief/, color: "#9a4943", shape: <>
    <path fill="#ffd578" d="M2 2h12v8h-1v1h-1v1h-1v1H9v1H7v-1H5v-1H4v-1H3v-1H2z"/>
    <path fill="#ef5b43" d="M4 4h8v6h-2v1H9v1H7v-1H6v-1H4z"/>
    <path fill="#a42a38" d="M8 4h4v6h-2v1H9v1H8z"/>
    <path fill="#fff0b9" d="M2 2h12v1H3v6H2zm5 3h2v2h2v1H9v2H7V8H5V7h2z"/>
  </> },
  { match: /spark|lithium|sodium|performance|optim|speed|energy|fast/, color: "#245989", shape: <>
    <path fill="#f58929" d="M8 2h4v2h-1v2h3v2h-2v2h-2v2H8v2H6v1H4v-2h1v-3H2V8h1V7h1V6h1V5h1V4h1V3h1z"/>
    <path fill="#ffe546" d="M8 1h4v1h-1v1h-1v2H9v1h4v1h-1v1h-1v1h-1v1H9v1H8v1H7v1H6v1H4v-1h1v-2h1V9H2V8h1V7h1V6h1V5h1V4h1V3h1z"/>
    <path fill="#fffdbc" d="M8 1h4v1H9v2H8v1H7v1H6v1H5V6h1V5h1V3h1z"/>
  </> },
  { match: /lib|api|book|guide|recipe|jei|rei|menu|config|chat/, color: "#634695", shape: <>
    <path fill="#492161" d="M2 3h2V2h9v1h1v10h-2v1H3v-1H2z"/>
    <path fill="#af78ff" d="M2 3h2V2h9v8H4v1H2z"/>
    <path fill="#703eb8" d="M4 3h1v7H4zm2 0h6v6H6z"/>
    <path fill="#fff3d2" d="M3 11h1v-1h9v2H4v1H3z"/>
    <path fill="#ffda5a" d="M8 4h2v1h1v2h-1v1H8V7H7V5h1zM3 3h2v1H3zm0 5h2v1H3z"/>
  </> },
  { match: /geyser|water|flood|ice|bridge|blue/, color: "#1c7584", shape: <>
    <path fill="#32bff5" d="M5 2h6v2h2v1h1v3h-1v2h-2v2h-1v2H6v-2H5v-2H3V8H2V5h1V4h2z"/>
    <path fill="#1370cd" d="M10 6h4v2h-1v2h-2v2h-1v2H8v-3h1V9h1z"/>
    <path fill="#86ffff" d="M5 2h6v1h1v1h1v2H3V4h2zM5 7h2v3H6V9H5z"/>
    <path fill="#fff" d="M5 3h4v1H6v1H5zM3 5h2v1H3z"/>
  </> },
];

export function ProjectIcon({ name }: { name: string }) {
  const hash = Array.from(name).reduce((n, c) => (n * 31 + c.charCodeAt(0)) >>> 0, 0);
  const sprite = sprites.find(item => item.match.test(name.toLowerCase())) ?? sprites[hash % sprites.length];
  return <span className="project-icon" style={{ backgroundColor: sprite.color }} aria-hidden="true">
    <svg viewBox="0 0 16 16" shapeRendering="crispEdges">{sprite.shape}</svg>
  </span>;
}
