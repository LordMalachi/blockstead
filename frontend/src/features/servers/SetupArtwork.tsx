import type { FirstServerPath } from "./FirstServerChooser";

// The moving details share a coordinate grid so they stay crisp at small sizes.
const artwork = {
  create: <>
    <path fill="#965834" d="M3 10h18v10H3z" />
    <path fill="#693f2d" d="M3 18h18v2H3zm3-4h3v2H6zm7 2h3v2h-3z" />
    <path fill="#d18649" d="M4 16h2v2H4zm7-2h2v2h-2zm6-1h2v3h-2z" />
    <path fill="#3b862d" d="M3 9h18v4h-2v1h-3v-2h-3v1H9v-1H6v2H3z" />
    <path fill="#83c53b" d="M3 9h18v2H3z" />
    <g className="sprout">
      <path fill="#337c36" d="M11 6h2v4h-2zM6 3h4v1h1v1h1v2H8V6H6zm7 1h1V3h2V2h4v3h-2v1h-2v1h-3z" />
      <path fill="#9cdb46" d="M6 3h4v1h1v2H9V5H6zm8 0h2V2h4v2h-4v1h-2z" />
    </g>
  </>,
  import: <>
    <path fill="#673820" d="M2 10h20v11H2z" />
    <path fill="#c17a2f" d="M3 13h18v6H3z" />
    <path fill="#efaa40" d="M4 13h14v5H4z" />
    <path fill="#8e5024" d="M4 15h16v1H4zm3-2h1v6H7zm10 0h1v6h-1z" />
    <g className="chest-lid">
      <path fill="#673820" d="M2 5h20v7H2z" />
      <path fill="#dd8b2d" d="M3 6h18v4H3z" />
      <path fill="#ffca60" d="M3 6h17v2H3z" />
      <path fill="#364450" d="M9 9h6v6H9z" />
      <path fill="#f2f4cc" d="M10 10h4v4h-4z" />
      <path fill="#909f97" d="M12 10h2v4h-2z" />
    </g>
  </>,
  modpack: <>
    <path fill="#5c3a99" d="M3 12h9v10H3zm10 0h9v10h-9z" />
    <path fill="#9e79da" d="M3 12h9v3H3zm10 0h9v3h-9z" />
    <path fill="#8054be" d="M3 15h6v5H3zm10 0h6v5h-6z" />
    <path fill="#d2b7ff" d="M4 12h4v2H4zm10 0h4v2h-4z" />
    <g className="pack-block">
      <path fill="#285474" d="M8 2h9v9H8z" />
      <path fill="#30a7ba" d="M8 2h6v7H8z" />
      <path fill="#7ce5e7" d="M8 2h9v3H8z" />
      <path fill="#dbffff" d="M9 2h4v2H9z" />
    </g>
  </>,
};

export function SetupArtwork({ path }: { path: FirstServerPath }) {
  return <svg className="choice-icon" viewBox="0 0 24 24" aria-hidden="true" shapeRendering="crispEdges">
    {artwork[path]}
  </svg>;
}
