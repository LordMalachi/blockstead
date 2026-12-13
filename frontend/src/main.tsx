import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { BrowserRouter } from "react-router-dom";
import App from "./App";
import { initTheme } from "./lib/theme";
import "@fontsource-variable/manrope";
import "@fontsource/jersey-25/latin-400.css";
import "./styles/index.css";

initTheme();
const client = new QueryClient({
  defaultOptions: {
    queries: {
      retry: 1,
      staleTime: 10_000,
      refetchIntervalInBackground: false,
    },
    mutations: { retry: false },
  },
});
createRoot(document.getElementById("root")!).render(<StrictMode><QueryClientProvider client={client}><BrowserRouter><App /></BrowserRouter></QueryClientProvider></StrictMode>);

// Registering this makes the dashboard installable; the worker itself never
// caches, so it cannot serve stale server state.
if ("serviceWorker" in navigator) {
  window.addEventListener("load", () => { void navigator.serviceWorker.register("/service-worker.js"); });
}
