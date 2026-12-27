import React from "react";
import { createRoot } from "react-dom/client";
import { App } from "./App.jsx";
import { AppBoundary } from "./AppBoundary.jsx";
import "./styles.css";
import "./gift-analytics.css";
import "./update.css";
import "./workflow.css";

import "./fans-query.css";
import "./workspace.css";
import "./daylight.css";
import "./insights.css";

createRoot(document.getElementById("root")).render(
  <React.StrictMode>
    <AppBoundary><App /></AppBoundary>
  </React.StrictMode>,
);
