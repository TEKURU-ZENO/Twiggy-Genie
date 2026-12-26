import React from "react";
import ReactDOM from "react-dom/client";
import App from "./App.jsx";
import Home from "./components/Home.jsx";
import { usePath } from "./router.js";
import "./index.css";

function Site() {
  return usePath() === "/" ? <Home /> : <App />;
}

ReactDOM.createRoot(document.getElementById("root")).render(
  <React.StrictMode>
    <Site />
  </React.StrictMode>
);
