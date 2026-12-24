import "@fontsource/ibm-plex-mono/latin-400.css";
import "@fontsource/ibm-plex-mono/latin-600.css";
import "@fontsource/ibm-plex-sans/latin-400.css";
import "@fontsource/ibm-plex-sans/latin-600.css";
import "@fontsource/saira-semi-condensed/latin-500.css";
import "@fontsource/saira-semi-condensed/latin-700.css";
import {createRoot} from "react-dom/client";
import {App} from "./App";
import {connect} from "./live/link";
import "./style.css";

connect();
createRoot(document.getElementById("root")!).render(<App />);
