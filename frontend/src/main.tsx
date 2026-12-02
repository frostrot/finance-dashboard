import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import "@fontsource-variable/inter";
import "@fontsource-variable/fraunces/opsz.css";
import "./styles/tokens.css";
import "./styles/app.css";
import { App } from "./AppShell";

createRoot(document.getElementById("root")!).render(<StrictMode><App /></StrictMode>);
