(options) => {
  const ATTR = options.attribute;
  const NAME_LIMIT = 200;

  const INTERACTIVE_SELECTOR = [
    "a[href]",
    "area[href]",
    "button",
    "input:not([type=hidden])",
    "select",
    "textarea",
    "summary",
    "[role=button]",
    "[role=link]",
    "[role=checkbox]",
    "[role=radio]",
    "[role=switch]",
    "[role=tab]",
    "[role=menuitem]",
    "[role=option]",
    "[role=combobox]",
    "[role=textbox]",
    "[role=searchbox]",
    "[contenteditable=''], [contenteditable=true]",
    "[onclick]",
    "[tabindex]:not([tabindex='-1'])",
  ].join(", ");

  const SENSITIVE_AUTOCOMPLETE = new Set([
    "current-password",
    "new-password",
    "one-time-code",
    "cc-number",
    "cc-csc",
    "cc-exp",
  ]);

  const clean = (text, limit = NAME_LIMIT) => {
    const collapsed = (text || "").replace(/\s+/g, " ").trim();
    return collapsed.length > limit ? collapsed.slice(0, limit) : collapsed;
  };

  const isVisible = (el) => {
    if (!el.isConnected) return false;
    const style = window.getComputedStyle(el);
    if (style.display === "none" || style.visibility === "hidden" || style.visibility === "collapse") {
      return false;
    }
    if (Number(style.opacity) === 0) return false;
    const rect = el.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
  };

  const inViewport = (el) => {
    const rect = el.getBoundingClientRect();
    return (
      rect.bottom > 0 &&
      rect.right > 0 &&
      rect.top < window.innerHeight &&
      rect.left < window.innerWidth
    );
  };

  const implicitRole = (el) => {
    const tag = el.tagName.toLowerCase();
    if (tag === "a" || tag === "area") return el.hasAttribute("href") ? "link" : null;
    if (tag === "button" || tag === "summary") return "button";
    if (tag === "select") return el.multiple || el.size > 1 ? "listbox" : "combobox";
    if (tag === "textarea") return "textbox";
    if (tag === "input") {
      const type = (el.getAttribute("type") || "text").toLowerCase();
      if (["button", "submit", "reset", "image"].includes(type)) return "button";
      if (type === "checkbox") return "checkbox";
      if (type === "radio") return "radio";
      if (type === "range") return "slider";
      if (type === "number") return "spinbutton";
      if (type === "search") return "searchbox";
      if (["text", "email", "tel", "url", "password"].includes(type)) return "textbox";
      return null;
    }
    return null;
  };

  const textOfIds = (ids) =>
    ids
      .split(/\s+/)
      .map((id) => document.getElementById(id))
      .filter(Boolean)
      .map((node) => node.textContent)
      .join(" ");

  const labelText = (el) => {
    if (el.labels && el.labels.length > 0) {
      return clean(Array.from(el.labels, (label) => label.textContent).join(" "));
    }
    const wrapping = el.closest("label");
    return wrapping ? clean(wrapping.textContent) : "";
  };

  const accessibleName = (el, label) => {
    const labelledBy = el.getAttribute("aria-labelledby");
    if (labelledBy) {
      const text = clean(textOfIds(labelledBy));
      if (text) return text;
    }
    const ariaLabel = clean(el.getAttribute("aria-label"));
    if (ariaLabel) return ariaLabel;
    if (label) return label;
    const tag = el.tagName.toLowerCase();
    if (tag === "input") {
      const type = (el.getAttribute("type") || "text").toLowerCase();
      if (["button", "submit", "reset"].includes(type)) {
        return clean(el.value) || (type === "submit" ? "Submit" : type === "reset" ? "Reset" : "");
      }
      if (type === "image") return clean(el.getAttribute("alt"));
    }
    if (tag === "img" || tag === "area") return clean(el.getAttribute("alt"));
    if (!["input", "select", "textarea"].includes(tag)) {
      const text = clean(el.innerText || el.textContent);
      if (text) return text;
      const img = el.querySelector("img[alt]");
      if (img) return clean(img.getAttribute("alt"));
    }
    return clean(el.getAttribute("title")) || clean(el.getAttribute("placeholder"));
  };

  const currentValue = (el) => {
    const tag = el.tagName.toLowerCase();
    if (tag === "select") {
      return {
        value: clean(Array.from(el.selectedOptions, (option) => option.text).join(", ")),
        masked: false,
      };
    }
    if (tag === "textarea") return { value: clean(el.value, 500), masked: false };
    if (tag === "input") {
      const type = (el.getAttribute("type") || "text").toLowerCase();
      if (["button", "submit", "reset", "image", "checkbox", "radio", "file"].includes(type)) {
        return { value: null, masked: false };
      }
      const autocomplete = (el.getAttribute("autocomplete") || "").toLowerCase().trim();
      const sensitive = type === "password" || SENSITIVE_AUTOCOMPLETE.has(autocomplete);
      if (sensitive) return { value: el.value ? "********" : "", masked: true };
      return { value: clean(el.value, 500), masked: false };
    }
    if (el.isContentEditable) return { value: clean(el.innerText, 500), masked: false };
    return { value: null, masked: false };
  };

  const isEnabled = (el) => {
    if (el.matches(":disabled")) return false;
    return el.closest("[aria-disabled=true]") === null;
  };

  // One random id per document, so the action layer can tell that an observation (and the
  // agent ids in it) belongs to a document that has since been replaced by a navigation.
  const DOC_ID = options.documentIdProperty;
  if (typeof window[DOC_ID] !== "string") {
    window[DOC_ID] = Date.now().toString(36) + "-" + Math.random().toString(36).slice(2, 10);
  }

  const candidates = Array.from(document.querySelectorAll(INTERACTIVE_SELECTOR));

  // Ids are never reused within a document: a counter on window survives across
  // observations, and an element keeps the id it was given first. Copies made by the
  // page (e.g. cloneNode) carry a duplicate id, so later duplicates get a fresh one.
  const COUNTER = "__browserAgentNextId";
  const used = new Set();
  const unstamped = [];
  let highest = 0;
  for (const el of candidates) {
    const existing = el.getAttribute(ATTR);
    if (existing && /^e\d+$/.test(existing) && !used.has(existing)) {
      used.add(existing);
      highest = Math.max(highest, Number(existing.slice(1)));
    } else {
      unstamped.push(el);
    }
  }
  let nextId = Math.max(window[COUNTER] || 1, highest + 1);
  for (const el of unstamped) {
    el.setAttribute(ATTR, "e" + nextId);
    nextId += 1;
  }
  window[COUNTER] = nextId;

  const elements = [];
  let visibleCount = 0;
  for (const el of candidates) {
    const visible = isVisible(el);
    if (visible) visibleCount += 1;
    if (!visible && !options.includeHidden) continue;
    if (elements.length >= options.maxElements) continue;
    const tag = el.tagName.toLowerCase();
    const label = labelText(el);
    const { value, masked } = currentValue(el);
    const checkable =
      tag === "input" && ["checkbox", "radio"].includes((el.getAttribute("type") || "").toLowerCase());
    const ariaChecked = el.getAttribute("aria-checked");
    elements.push({
      agent_id: el.getAttribute(ATTR),
      tag,
      role: el.getAttribute("role") || implicitRole(el),
      name: accessibleName(el, label),
      label: label || null,
      placeholder: clean(el.getAttribute("placeholder")) || null,
      input_type: tag === "input" ? (el.getAttribute("type") || "text").toLowerCase() : null,
      href: el.hasAttribute("href") ? el.href || el.getAttribute("href") : null,
      value,
      value_masked: masked,
      checked: checkable ? el.checked : ariaChecked === null ? null : ariaChecked === "true",
      visible,
      in_viewport: visible && inViewport(el),
      enabled: isEnabled(el),
    });
  }

  const bodyText = clean(document.body ? document.body.innerText : "", Number.MAX_SAFE_INTEGER);

  const passwordFields = Array.from(document.querySelectorAll("input[type=password]"));
  const hasPasswordField = passwordFields.some(isVisible);

  const captchaMarkers = [];
  const captchaFrame = /recaptcha|hcaptcha|turnstile|challenges\.cloudflare\.com|captcha/i;
  for (const frame of document.querySelectorAll("iframe")) {
    const source = `${frame.getAttribute("src") || ""} ${frame.getAttribute("title") || ""}`;
    if (captchaFrame.test(source)) captchaMarkers.push(`iframe:${clean(source, 120)}`);
  }
  const captchaSelectors = [
    ".g-recaptcha",
    ".h-captcha",
    ".cf-turnstile",
    "[data-sitekey]",
    "[id*=captcha i]",
    "[class*=captcha i]",
    "[name*=captcha i]",
    "script[src*=recaptcha i]",
    "script[src*=hcaptcha i]",
    "script[src*=turnstile i]",
  ];
  for (const selector of captchaSelectors) {
    if (document.querySelector(selector)) captchaMarkers.push(`element:${selector}`);
  }
  if (/\bcaptcha\b/i.test(bodyText)) captchaMarkers.push("text:captcha");

  return {
    document_id: window[DOC_ID],
    url: window.location.href,
    title: document.title,
    text: bodyText.slice(0, options.maxTextChars),
    text_truncated: bodyText.length > options.maxTextChars,
    elements,
    interactive_total: candidates.length,
    interactive_visible: visibleCount,
    elements_truncated: (options.includeHidden ? candidates.length : visibleCount) > elements.length,
    signals: {
      has_password_field: hasPasswordField,
      likely_captcha: captchaMarkers.length > 0,
      captcha_markers: captchaMarkers,
    },
  };
}
