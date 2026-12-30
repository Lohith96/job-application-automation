// Understands what the user types while a question is open.
const NUMBERS = Object.fromEntries("zero one two three four five six seven eight nine ten eleven twelve".split(" ").map((w, i) => [w, String(i)]));
const normal = text => text.toLowerCase().replace(/[’']/g, "").replace(/[^\p{L}\p{N}\s]/gu, " ").split(/\s+/).filter(Boolean).map(w => NUMBERS[w] || w).join(" ");
const inside = (part, whole) => ` ${whole} `.includes(` ${part} `);

export function matchOption(text, options) {
  const wanted = normal(text);
  const exact = options.filter(o => normal(o) === wanted);
  if (exact.length || !wanted) return exact.length === 1 ? exact[0] : "";
  const yesNo = /^(?:yes|yeah|yep)\b/.test(wanted) ? "yes" : /^(?:no|nope)\b/.test(wanted) ? "no" : "";
  if (yesNo) {
    const hits = options.filter(o => normal(o).split(" ")[0] === yesNo);
    return hits.length === 1 ? hits[0] : "";
  }
  // “not a veteran” must never pick “veteran”.
  if (/\b(?:not|dont|never|neither|except)\b/.test(wanted)) return "";
  let hits = options.filter(o => normal(o).length > 3 && inside(normal(o), wanted));
  if (!hits.length && wanted.length > 3) hits = options.filter(o => inside(wanted, normal(o)));
  return hits.length === 1 ? hits[0] : "";
}

export function readAnswer(text, field) {
  const command = text.trim().toLowerCase().replace(/[.!?]+$/, "");
  const options = field.options || [];
  if (/^(?:why|why are you asking|explain|explain this question|what does this mean)$/.test(command)) return {type: "why"};
  if (/^(?:please )?(?:go )?(?:back|previous)(?: question)?(?: please)?$/.test(command)) return {type: "back"};
  if (/^(?:skip|leave|ignore) (?:all|the rest|everything|the others|all (?:the )?optional(?: questions| ones)?|(?:the )?remaining(?: questions)?)$/.test(command)) return {type: "skip-all"};
  if (/^(?:please )?(?:skip|skip (?:this|it)(?: one| question)?|leave (?:this|it) (?:blank|empty))$/.test(command)) return {type: "skip"};
  if (/^(?:next|next question|continue|submit answers|apply answers|apply answers and continue|done)$/.test(command) && !matchOption(command, options)) return {type: "next"};
  // Requests about the form, other fields or the application go to the assistant.
  if (/\?\s*$/.test(text) || /^(?:please )?(?:set|change|update|correct|fix|clear|show|list|click|press|upload|fetch|stop|cancel|quit|why|what|how|who|when|where|can you|could you|don'?t|do not)\b/i.test(command)) return {type: "other"};
  const literal = text.trim().replace(/^(?:(?:my |the )?answer(?: is|:)?|choose|select|use|pick|put|enter|type|it(?:'|’)?s|it is|i(?:'|’)?d say)\s+/i, "").trim();
  if (field.kind === "checkboxes") {
    const parts = literal.split(/\s*(?:[,;]|\band\b)\s*/i).filter(Boolean);
    const whole = options.find(o => normal(o) === normal(literal));
    const picked = whole ? [whole] : parts.map(part => matchOption(part, options));
    return picked.length && picked.every(Boolean) ? {type: "answer", value: options.filter(o => picked.includes(o)).join("; ")}
      : {type: "unclear", text: "Type choices from the list, separated by commas."};
  }
  if (options.length) {
    const choice = matchOption(literal, options);
    return choice ? {type: "answer", value: choice} : {type: "unclear", text: "I couldn’t match that to one choice. Type or click one from the list."};
  }
  if (field.input_type === "range") {
    const number = normal(literal).match(/^\d+/);
    return number ? {type: "answer", value: number[0]} : {type: "unclear", text: "Type a number" + (field.format ? " from " + field.format : "") + "."};
  }
  if (field.input_type === "date") {
    const iso = literal.match(/^\d{4}-\d{2}-\d{2}$/), us = literal.match(/^(\d{1,2})\/(\d{1,2})\/(\d{4})$/);
    const value = iso ? iso[0] : us ? `${us[3]}-${us[1].padStart(2, "0")}-${us[2].padStart(2, "0")}` : "";
    return value && !isNaN(Date.parse(value)) ? {type: "answer", value} : {type: "unclear", text: "Type the date as MM/DD/YYYY."};
  }
  return literal ? {type: "answer", value: literal} : {type: "other"};
}
