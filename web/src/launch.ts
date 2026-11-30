/** SMART launch URL (`launch.html?iss=…&launch=…`): discover the EHR's auth server and redirect. */
import { authorize, browserDeps, SmartError } from "./auth/smart";
import { config, redirectUri } from "./config";

const status = document.getElementById("status");

authorize(new URLSearchParams(window.location.search), { ...config, redirectUri: redirectUri() }, browserDeps())
  .then((url) => window.location.assign(url))
  .catch((e: unknown) => {
    if (status) {
      status.setAttribute("role", "alert");
      status.textContent = e instanceof SmartError ? e.message : "The app could not connect to the EHR. Relaunch it from the EHR.";
    }
  });
