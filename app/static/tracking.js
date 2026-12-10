let state = document.querySelector("#tracking-state");

async function refreshProgress() {
  try {
    const url = new URL(window.location.href);
    url.searchParams.set("fragment", "true");
    const response = await fetch(url, { cache: "no-store" });
    if (response.ok) {
      const documentFragment = new DOMParser().parseFromString(await response.text(), "text/html");
      const nextState = documentFragment.querySelector("#tracking-state");
      if (nextState && nextState.outerHTML !== state.outerHTML) {
        state.replaceWith(nextState);
        state = nextState;
      }
    }
  } catch {
    // Keep the last visible state and retry on the next poll.
  } finally {
    if (state.dataset.running === "true") {
      window.setTimeout(refreshProgress, 2000);
    }
  }
}

window.setTimeout(refreshProgress, 2000);
