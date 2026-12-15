(function () {
  function sleep(ms) {
    return new Promise((resolve) => setTimeout(resolve, ms));
  }

  const DEFAULT_TURN_SELECTOR = '[data-testid^="conversation-turn-"]';

  function findScrollContainer(turnSelector) {
    const turn = document.querySelector(turnSelector || DEFAULT_TURN_SELECTOR);
    if (!turn) {
      return (
        document.scrollingElement ||
        document.documentElement ||
        document.body
      );
    }

    let el = turn.parentElement;
    while (el && el !== document.body) {
      const style = getComputedStyle(el);
      const overflowY = style.overflowY;
      if (
        (overflowY === "auto" || overflowY === "scroll") &&
        el.scrollHeight > el.clientHeight + 8
      ) {
        return el;
      }
      el = el.parentElement;
    }

    const main = document.querySelector("main");
    return main || document.scrollingElement || document.documentElement;
  }

  /**
   * Scroll upward so lazily loaded older turns are present in the DOM.
   */
  async function scrollConversationToTop(options) {
    const container = findScrollContainer(options?.turnSelector || DEFAULT_TURN_SELECTOR);
    // Chats are read from the bottom. If the reader was there, put them back after the climb.
    const wasAtBottom = container.scrollHeight - container.scrollTop - container.clientHeight < 80;
    try {
      return await climbToTop(options, container);
    } finally {
      if (wasAtBottom) {
        container.scrollTop = container.scrollHeight;
        if (container !== document.scrollingElement) window.scrollTo(0, document.documentElement.scrollHeight);
      }
    }
  }

  async function climbToTop(options, container) {
    const maxIterations = options?.maxIterations ?? 300;
    const delayMs = options?.delayMs ?? 120;
    const turnSelector = options?.turnSelector || DEFAULT_TURN_SELECTOR;

    let prevTurnCount = -1;
    let prevHeight = -1;
    let stablePasses = 0;

    for (let i = 0; i < maxIterations; i++) {
      container.scrollTop = 0;
      if (container !== document.scrollingElement) {
        window.scrollTo(0, 0);
      }
      await sleep(delayMs);

      const turnCount = document.querySelectorAll(turnSelector).length;
      const height = container.scrollHeight;

      const stable =
        turnCount === prevTurnCount &&
        height === prevHeight &&
        container.scrollTop <= 1;

      if (stable) {
        stablePasses += 1;
        if (stablePasses >= 3) {
          return { ok: true, turnCount };
        }
      } else {
        stablePasses = 0;
      }

      prevTurnCount = turnCount;
      prevHeight = height;
    }

    return {
      ok: false,
      turnCount: document.querySelectorAll(turnSelector).length,
      message:
        "Could not confirm the full conversation loaded after scrolling.",
    };
  }

  globalThis.HiveScroll = {
    scrollConversationToTop,
    findScrollContainer,
  };
})();
