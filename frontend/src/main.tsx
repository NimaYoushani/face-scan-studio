import { createRoot } from "react-dom/client";
import { App } from "./app/App";
import "./styles/index.css";

// No <StrictMode>: the phone page owns a camera, a WebSocket and a wake lock; opening them twice in development would
// show two permission prompts and two pairing attempts.
const el = document.getElementById("root");
if (!el) throw new Error("#root is missing from index.html");
createRoot(el).render(<App />);
