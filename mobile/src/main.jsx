import React from "react";
import { createRoot } from "react-dom/client";
import "@fontsource/mukta/400.css";
import "@fontsource/mukta/600.css";
import "@fontsource/yatra-one/400.css";
// Scripts for the newer languages, bundled so they work offline. Browsers only fetch a font file
// when text in that script is on screen (unicode-range), so they cost nothing until used.
import "@fontsource/noto-sans-bengali/400.css";
import "@fontsource/noto-sans-tamil/400.css";
import "@fontsource/noto-sans-telugu/400.css";
import "@fontsource/noto-sans-kannada/400.css";
import "@fontsource/noto-sans-malayalam/400.css";
import "@fontsource/noto-sans-gujarati/400.css";
import "@fontsource/noto-sans-gurmukhi/400.css";
import "@fontsource/noto-sans-oriya/400.css";
import "@fontsource/noto-nastaliq-urdu/400.css";
import "./styles.css";
import "./theme-classic.css";
import App from "./App";

createRoot(document.getElementById("root")).render(<App />);
