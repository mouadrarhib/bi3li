// E.164 country calling codes use one to three digits.
const twoDigitCallingCodes = new Set([
  "20", "27", "30", "31", "32", "33", "34", "36", "39", "40", "41", "43", "44", "45", "46",
  "47", "48", "49", "51", "52", "53", "54", "55", "56", "57", "58", "60", "61", "62", "63",
  "64", "65", "66", "81", "82", "84", "86", "90", "91", "92", "93", "94", "95", "98",
]);

export function maskedAccountNumber(number: string | null | undefined): string | null {
  const digits = number?.replace(/[ ().-]/g, "").replace(/^\+/, "");
  if (!digits || !/^[1-9]\d{5,14}$/.test(digits)) return null;

  const countryLength = /^[17]/.test(digits) ? 1 : twoDigitCallingCodes.has(digits.slice(0, 2)) ? 2 : 3;
  const hiddenLength = digits.length - countryLength - 4;
  if (hiddenLength < 1) return null;
  const mask = "•".repeat(hiddenLength).replace(/.{3}(?=.)/g, "$& ");
  return `+${digits.slice(0, countryLength)} ${mask} ${digits.slice(-4)}`;
}

export function whatsappProviderName(provider: unknown): string | undefined {
  if (provider === "meta") return "Meta";
  if (provider === "gowa") return "GoWA";
}
