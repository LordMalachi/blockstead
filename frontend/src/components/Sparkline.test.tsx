import { fireEvent, render, screen } from "@testing-library/react";
import { toneForPercent } from "../lib/metrics";
import { MetricBar, Sparkline } from "./Sparkline";

test("toneForPercent classifies healthy, warning, and danger thresholds", () => {
  expect(toneForPercent(42)).toBe("ok");
  expect(toneForPercent(85)).toBe("warn");
  expect(toneForPercent(95)).toBe("danger");
});

test("Sparkline renders empty placeholder and interactive point readout on hover", () => {
  const { rerender } = render(<Sparkline samples={[]} label="Host CPU history" percent />);
  expect(screen.getByText("No samples yet")).toBeVisible();

  rerender(
    <Sparkline
      samples={[
        { value: 12, at: "2026-07-19T14:59:00Z" },
        { value: 48, at: "2026-07-19T15:00:00Z" },
      ]}
      label="Host CPU history"
      percent
    />,
  );
  expect(screen.getByText("Peak 48%")).toBeVisible();

  const svg = screen.getByRole("img", { name: "Host CPU history" });
  Object.defineProperty(svg, "getBoundingClientRect", {
    value: () => ({ left: 0, width: 100, top: 0, bottom: 44, height: 44, right: 100 }),
  });
  fireEvent.mouseMove(svg, { clientX: 98 });
  expect(screen.getByText("48%")).toBeVisible();

  fireEvent.mouseLeave(svg);
  expect(screen.getByText("Peak 48%")).toBeVisible();
});

test("MetricBar renders clamped tone bar", () => {
  const { container } = render(<MetricBar value={95} />);
  const bar = container.querySelector(".metric-bar");
  expect(bar).toHaveClass("metric-bar--danger");
  expect(container.querySelector(".metric-bar__fill")).toHaveStyle({ width: "95.0%" });
});
