import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { AuthPage } from "./AuthPage";

test("labels the first administrator form", () => {
  render(<AuthPage setup onSuccess={() => undefined} />);
  expect(screen.getByRole("heading", { name: "Welcome to Blockstead" })).toBeVisible();
  expect(screen.getByLabelText("Username")).toBeRequired();
  expect(screen.getByLabelText("Username")).toHaveAttribute("autocapitalize", "none");
  expect(screen.getByLabelText("Username")).toHaveAttribute("spellcheck", "false");
  expect(screen.getByLabelText("Password")).toHaveAttribute("type", "password");
  expect(screen.queryByText("Forgot your password?")).not.toBeInTheDocument();
});

test("shows local password recovery instructions when signing in", () => {
  render(<AuthPage setup={false} onSuccess={() => undefined} />);
  expect(screen.getByText("Forgot your password?")).toBeVisible();
  expect(screen.getByText("sudo blockstead reset-password")).toBeInTheDocument();
  expect(screen.getByText(/signs out every existing Blockstead session/i)).toBeInTheDocument();
});

test("tracks the minimum length and reveals the password only on request", async () => {
  const user = userEvent.setup();
  render(<AuthPage setup onSuccess={() => undefined} />);
  const password = screen.getByLabelText("Password");
  await user.type(password, "short");
  expect(password).toHaveAccessibleDescription("7 more to reach 12");
  await user.type(password, " example");
  expect(password).toHaveAccessibleDescription("Minimum length met");
  await user.click(screen.getByRole("button", { name: "Show password" }));
  expect(password).toHaveAttribute("type", "text");
  await user.click(screen.getByRole("button", { name: "Hide password" }));
  expect(password).toHaveAttribute("type", "password");
  expect(password).toHaveValue("short example");
});
