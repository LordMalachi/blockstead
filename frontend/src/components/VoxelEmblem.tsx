interface VoxelPalette {
  top: string;
  left: string;
  right: string;
  accent: string;
}

const PALETTES: Record<string, VoxelPalette> = {
  paper: { top: "#6cc79a", left: "#2f7d58", right: "#215a3f", accent: "#b6f0cf" },
  fabric: { top: "#e4be6c", left: "#b48332", right: "#845d1e", accent: "#f8e4a8" },
  vanilla: { top: "#69b85b", left: "#7b5a3c", right: "#5b412a", accent: "#9fdf8b" },
  forge: { top: "#dd8c54", left: "#9d562d", right: "#723c1d", accent: "#f7be94" },
  neoforge: { top: "#de7c4e", left: "#9f4623", right: "#702f17", accent: "#f8b490" },
  quilt: { top: "#ad88e8", left: "#724ea8", right: "#52357f", accent: "#d8c3fb" },
  unknown: { top: "#9aa59d", left: "#69736c", right: "#4c544e", accent: "#c5cec8" },
};

export function VoxelEmblem({
  distribution,
  size = 34,
  className = "",
}: {
  distribution: string;
  size?: number;
  className?: string;
}) {
  const key = distribution.trim().toLowerCase();
  const palette = PALETTES[key] ?? PALETTES.unknown;

  return (
    <svg
      className={className ? `voxel-emblem ${className}` : "voxel-emblem"}
      width={size}
      height={size}
      viewBox="0 0 36 36"
      aria-hidden="true"
    >
      {/* Top diamond face */}
      <polygon points="18,4 31,11.5 18,19 5,11.5" fill={palette.top} />
      {/* Left face */}
      <polygon points="5,11.5 18,19 18,32.5 5,25" fill={palette.left} />
      {/* Right face */}
      <polygon points="31,11.5 18,19 18,32.5 31,25" fill={palette.right} />
      {/* Pixel top highlight */}
      <polygon points="18,7 25.5,11.5 18,16 10.5,11.5" fill={palette.accent} opacity="0.45" />
      {/* Crisp isometric edge lines */}
      <polyline
        points="18,4 31,11.5 31,25 18,32.5 5,25 5,11.5 18,4"
        fill="none"
        stroke="rgba(0,0,0,0.22)"
        strokeWidth="1"
        strokeLinejoin="round"
      />
      <line x1="18" y1="19" x2="18" y2="32.5" stroke="rgba(0,0,0,0.2)" strokeWidth="1" />
    </svg>
  );
}
