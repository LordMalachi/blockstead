import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { vi } from "vitest";
import type { Profile } from "../../api/client";
import { QuickJumpModal } from "./QuickJumpModal";

const profiles: Profile[] = [
  {
    id: "srv-1",
    name: "Survival SMP",
    server_directory: "/srv/smp",
    distribution: "paper",
    minecraft_version: "1.21.4",
    loader_version: null,
    is_fixture: false,
  },
];

test("filters server destinations, hides owner routes for viewers, and navigates on Enter", () => {
  const onClose = vi.fn();
  const onSelectTheme = vi.fn();

  const { rerender } = render(
    <MemoryRouter initialEntries={["/servers"]}>
      <Routes>
        <Route
          path="*"
          element={
            <QuickJumpModal
              open
              onClose={onClose}
              role="viewer"
              profiles={profiles}
              onSelectTheme={onSelectTheme}
            />
          }
        />
      </Routes>
    </MemoryRouter>,
  );

  const search = screen.getByRole("searchbox", { name: /Jump to page/i });
  fireEvent.change(search, { target: { value: "Survival Console" } });
  expect(screen.getByText("No matching destinations.")).toBeVisible();

  rerender(
    <MemoryRouter initialEntries={["/servers"]}>
      <Routes>
        <Route path="*" element={<QuickJumpModal open onClose={onClose} role="owner" profiles={profiles} onSelectTheme={onSelectTheme} />} />
        <Route path="/servers/srv-1/console" element={<p>Console Destination</p>} />
      </Routes>
    </MemoryRouter>,
  );

  fireEvent.change(screen.getByRole("searchbox", { name: /Jump to page/i }), {
    target: { value: "Survival Console" },
  });
  expect(screen.getByText("Survival SMP → Console")).toBeVisible();
  fireEvent.keyDown(search, { key: "Enter" });
  expect(onClose).toHaveBeenCalledTimes(1);
});

test("triggers theme switch from quick jump", () => {
  const onClose = vi.fn();
  const onSelectTheme = vi.fn();
  render(
    <MemoryRouter>
      <QuickJumpModal open onClose={onClose} role="owner" profiles={[]} onSelectTheme={onSelectTheme} />
    </MemoryRouter>,
  );

  fireEvent.change(screen.getByRole("searchbox", { name: /Jump to page/i }), {
    target: { value: "Dark Forest" },
  });
  fireEvent.click(screen.getByRole("option", { name: /Theme: Dark Forest/ }));
  expect(onSelectTheme).toHaveBeenCalledWith("dark");
  expect(onClose).toHaveBeenCalledTimes(1);
});

test("supports biome themes like Nether Ember from quick jump", () => {
  const onClose = vi.fn();
  const onSelectTheme = vi.fn();
  render(
    <MemoryRouter>
      <QuickJumpModal open onClose={onClose} role="owner" profiles={[]} onSelectTheme={onSelectTheme} />
    </MemoryRouter>,
  );

  fireEvent.change(screen.getByRole("searchbox", { name: /Jump to page/i }), {
    target: { value: "Nether Ember" },
  });
  fireEvent.click(screen.getByRole("option", { name: /Theme: Nether Ember/ }));
  expect(onSelectTheme).toHaveBeenCalledWith("nether");
  expect(onClose).toHaveBeenCalledTimes(1);
});
