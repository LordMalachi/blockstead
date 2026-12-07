import { type FieldError } from "../api/client";
import { Button } from "./Button";

/**
 * Inline message for one invalid form control: what's wrong, how to format it, and —
 * whenever a `suggestion` is available — a one-click fix that hands the corrected value
 * back to the caller. `id` must match the control's `aria-describedby`.
 */
export function FieldNotice({ id, error, onUseSuggestion }: { id: string; error: FieldError; onUseSuggestion?: (suggestion: string) => void }) {
  const suggestion = error.suggestion;
  return <p className="field-error" id={id} role="alert">
    <span>{error.message}</span>
    {error.rule && <small>{error.rule}</small>}
    {suggestion && onUseSuggestion && <Button type="button" className="button--secondary button--small" onClick={() => onUseSuggestion(suggestion)}>
      {`Use suggested name: “${suggestion}”`}
    </Button>}
  </p>;
}
