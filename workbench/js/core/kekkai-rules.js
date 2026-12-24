export const TAIKO_ARGS = ["taiko_star_rule", "taiko_order"];
export const FISH_ARGS = ["fish_star_rule", "fish_order"];

export function getActivationFieldVisibility(cardType) {
  const ct = String(cardType || "");
  return {
    showTaiko: ct !== "斗鱼",
    showFish: ct !== "太鼓",
  };
}

export function isActivationArgVisible(cardType, argName) {
  const { showTaiko, showFish } = getActivationFieldVisibility(cardType);
  if (TAIKO_ARGS.includes(argName)) return showTaiko;
  if (FISH_ARGS.includes(argName)) return showFish;
  return true;
}

export function resolveCardTypeFromArgs(taskArgs) {
  if (!taskArgs || !Array.isArray(taskArgs.activation_config)) return "";
  for (const field of taskArgs.activation_config) {
    if (field && field.name === "card_type") {
      return String(field.value || "");
    }
  }
  return "";
}
