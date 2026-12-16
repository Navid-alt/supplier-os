// The language module runs first: it reads ?lang= / localStorage and
// every dictionary module registers its area before anything renders.
import "./i18n";
import "./i18n/core";
import "./i18n/review";
import "./i18n/tenders";
import "./i18n/kpis";
import React from "react";
import ReactDOM from "react-dom/client";
import { BrowserRouter } from "react-router-dom";
import App from "./App";
import "./index.css";

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <BrowserRouter>
      <App />
    </BrowserRouter>
  </React.StrictMode>
);
