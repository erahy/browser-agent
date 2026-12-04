(el, options) => {
  // Describes the live state of an action target, so the executor can refuse an action with a
  // precise reason instead of waiting for Playwright's actionability checks to time out.
  const clean = (text) => (text || "").replace(/\s+/g, " ").trim();

  // Same visibility rule as observe.js, so "visible" means the same thing in both places.
  const isVisible = (node) => {
    if (!node.isConnected) return false;
    const style = window.getComputedStyle(node);
    if (style.display === "none" || style.visibility === "hidden" || style.visibility === "collapse") {
      return false;
    }
    if (Number(style.opacity) === 0) return false;
    const rect = node.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
  };

  const SENSITIVE_AUTOCOMPLETE = new Set([
    "current-password",
    "new-password",
    "one-time-code",
    "cc-number",
    "cc-csc",
    "cc-exp",
  ]);
  const NOT_TEXT_INPUTS = new Set([
    "button",
    "checkbox",
    "color",
    "file",
    "hidden",
    "image",
    "radio",
    "range",
    "reset",
    "submit",
  ]);
  const CHECKABLE_ROLES = new Set(["checkbox", "radio", "switch", "menuitemcheckbox"]);

  const tag = el.tagName.toLowerCase();
  const inputType = tag === "input" ? (el.getAttribute("type") || "text").toLowerCase() : null;
  const role = el.getAttribute("role");
  const autocomplete = (el.getAttribute("autocomplete") || "").toLowerCase().trim();
  const form = el.form || el.closest("form");

  const captchaFrame = /recaptcha|hcaptcha|turnstile|challenges\.cloudflare\.com|captcha/i;
  const isCaptcha =
    el.closest(options.captchaSelector) !== null ||
    (tag === "iframe" && captchaFrame.test(`${el.getAttribute("src") || ""} ${el.getAttribute("title") || ""}`)) ||
    (form !== null &&
      (form.querySelector(options.captchaSelector) !== null ||
        Array.from(form.querySelectorAll("iframe")).some((frame) =>
          captchaFrame.test(`${frame.getAttribute("src") || ""} ${frame.getAttribute("title") || ""}`),
        )));

  return {
    tag,
    input_type: inputType,
    role,
    visible: isVisible(el),
    enabled: !el.matches(":disabled") && el.closest("[aria-disabled=true]") === null,
    text_entry:
      tag === "textarea" || el.isContentEditable || (tag === "input" && !NOT_TEXT_INPUTS.has(inputType)),
    read_only: (tag === "input" || tag === "textarea") && el.readOnly,
    checkable:
      (tag === "input" && (inputType === "checkbox" || inputType === "radio")) ||
      CHECKABLE_ROLES.has(role),
    is_radio: inputType === "radio" || role === "radio",
    is_select: tag === "select",
    options:
      tag === "select"
        ? Array.from(el.options, (option) => ({
            value: option.value,
            label: clean(option.text),
            disabled: option.disabled,
          }))
        : [],
    in_form: form !== null,
    sensitive: inputType === "password" || SENSITIVE_AUTOCOMPLETE.has(autocomplete),
    captcha: isCaptcha,
  };
}
