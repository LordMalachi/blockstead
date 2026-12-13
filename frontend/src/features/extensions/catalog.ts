export type CatalogSource = "modrinth" | "hangar" | "curseforge";

export const SOURCE_LABELS: Record<CatalogSource, string> = {
  modrinth: "Modrinth",
  hangar: "Hangar (PaperMC)",
  curseforge: "CurseForge",
};
