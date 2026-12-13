import { NavIcon } from "../../components/NavIcon";
import { SetupArtwork } from "./SetupArtwork";

export type FirstServerPath = "create" | "import" | "modpack";

const choices: Array<{
  value: FirstServerPath;
  title: string;
  detail: string;
}> = [
  {
    value: "create",
    title: "Create a new server",
    detail: "Start a fresh world with your choice of server software.",
  },
  {
    value: "import",
    title: "Use an existing server",
    detail: "Bring your world and settings over from a server folder.",
  },
  {
    value: "modpack",
    title: "Start with a modpack",
    detail: "Find a Modrinth pack or import a local .mrpack file.",
  },
];

export function FirstServerChooser({
  value,
  onChange,
}: {
  value: FirstServerPath;
  onChange: (value: FirstServerPath) => void;
}) {
  return <div className="first-server-choices" role="group" aria-label="First server setup method">
    {choices.map(choice => <button
      key={choice.value}
      type="button"
      className={`first-server-choice first-server-choice--${choice.value}`}
      aria-pressed={value === choice.value}
      onClick={() => onChange(choice.value)}
    >
      <SetupArtwork path={choice.value} />
      {choice.value === "create" && <small>Recommended</small>}
      <span className="choice-marker">{value === choice.value && <NavIcon name="check" />}</span>
      <strong>{choice.title}</strong>
      <span className="choice-detail">{choice.detail}</span>
    </button>)}
  </div>;
}
