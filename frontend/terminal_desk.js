// Desk appearance and navigation do not change the instrument, account or study settings.
window.QuantosDesk = (() => {
  const key = "quantos.terminal.tone";
  const root = document.documentElement;
  function preference() {
    try {
      return localStorage.getItem(key) === "classic" ? "classic" : "soft";
    } catch {
      return "soft";
    }
  }
  root.dataset.tone = preference();

  function setupPalette(redraw) {
    const group = document.getElementById("tones");
    const buttons = [...group.querySelectorAll("button")];
    function apply(tone) {
      const changed = root.dataset.tone !== tone;
      root.dataset.tone = tone;
      for (const button of buttons) button.setAttribute("aria-pressed", String(button.value === tone));
      if (changed) redraw();
    }
    for (const button of buttons) {
      button.addEventListener("click", () => {
        apply(button.value);
        try {
          localStorage.setItem(key, button.value);
        } catch {
          /* Use the current tab only. */
        }
      });
    }
    group.addEventListener("keydown", (event) => {
      if (!["ArrowLeft", "ArrowRight"].includes(event.key)) return;
      event.preventDefault();
      event.stopPropagation();
      const next = buttons.find((button) => button !== event.target);
      next.focus();
      next.click();
    });
    window.addEventListener("storage", (event) => {
      if (event.key === key || event.key === null) apply(preference());
    });
    apply(preference());
  }

  // Keep the real controls in place for keyboard shortcuts, scrolling and focus.
  // The popover invokes the same handlers as the original buttons.
  function setupStrip(strip, label) {
    const tabs = strip.classList.contains("tile-controls");
    const items = [...strip.querySelectorAll(tabs ? ".btn-tab" : ".cmd-chip")];
    const owner = strip.parentElement;
    const more = document.createElement("button");
    const menu = document.createElement("div");
    const supportsMenu = typeof menu.showPopover === "function";
    if (supportsMenu) {
      more.type = "button";
      more.className = "more-tabs";
      more.textContent = "•••";
      more.setAttribute("aria-label", label);
      more.title = label;
      menu.className = "menu-list";
      menu.popover = "auto";
      menu.id = (strip.closest(".tile")?.id || "commands") + "-overflow";
      more.setAttribute("popovertarget", menu.id);
      strip.after(more);
      document.body.append(menu);
      menu.addEventListener("beforetoggle", (event) => {
        if (event.newState !== "open") return;
        menu.replaceChildren();
        const bounds = strip.getBoundingClientRect();
        for (const item of items) {
          const box = item.getBoundingClientRect();
          if (!box.width || (box.left >= bounds.left - 1 && box.right <= bounds.right + 1)) continue;
          const choice = document.createElement("button");
          choice.type = "button";
          choice.textContent = item.textContent;
          choice.title = item.title;
          choice.disabled = !!item.disabled;
          choice.onclick = () => {
            menu.hidePopover();
            if (tabs) item.focus({ preventScroll: true });
            item.click();
          };
          menu.append(choice);
        }
      });
      menu.addEventListener("toggle", (event) => {
        if (event.newState !== "open") return;
        const box = more.getBoundingClientRect();
        menu.style.left = Math.max(3, box.right - menu.offsetWidth) + "px";
        menu.style.top = Math.max(3, Math.min(innerHeight - menu.offsetHeight - 4, box.bottom + 3)) + "px";
      });
    }

    function fit() {
      const current = items.find((item) => item.classList.contains("active"));
      if (tabs) for (const item of items) item.setAttribute("aria-pressed", String(item === current));
      if (supportsMenu) {
        more.hidden = true;
        strip.style.removeProperty("max-width");
        if (!strip.clientWidth) return;
        if (strip.scrollWidth > strip.clientWidth + 1) {
          more.hidden = false;
          const available = strip.clientWidth;
          const gap = parseFloat(getComputedStyle(strip).columnGap) || 0;
          let width = -gap;
          let start = 0;
          const activeIndex = items.indexOf(current);
          // If the active tab is late in the list, keep its entire label visible.
          const widths = items.map((item) => item.getBoundingClientRect().width + gap);
          for (let i = 0; i < items.length; i++) {
            if (width + widths[i] > available && i > activeIndex) break;
            width += widths[i];
            while (width > available && start < i) width -= widths[start++];
          }
          if (width > 0) strip.style.maxWidth = Math.min(available, Math.ceil(width)) + "px";
          strip.scrollLeft = widths.slice(0, start).reduce((sum, w) => sum + w, 0);
        }
      } else if (current) current.scrollIntoView({ block: "nearest", inline: "nearest" });
    }
    const observer = new ResizeObserver(fit);
    observer.observe(owner);
    if (tabs) {
      observer.observe(owner.querySelector(".tile-title"));
      new MutationObserver(fit).observe(strip, { subtree: true, attributes: true, attributeFilter: ["class"] });
    }
    document.fonts.ready.then(fit);
    fit();
  }

  function install(redraw) {
    setupPalette(redraw);
    const en = root.lang === "en";
    document
      .querySelectorAll(".tile-controls")
      .forEach((el) => setupStrip(el, en ? "More functions" : "其他功能"));
    setupStrip(document.querySelector(".cmd-hints"), en ? "Command shortcuts" : "常用指令");
  }
  return { install };
})();
