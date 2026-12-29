const rupeeFormatter = new Intl.NumberFormat("en-IN", {
  style: "currency",
  currency: "INR",
  maximumFractionDigits: 0,
});

/** Formats a whole-rupee amount, e.g. 205 → "₹205", 1250 → "₹1,250". */
export function formatRupees(amount: number): string {
  return rupeeFormatter.format(Math.round(amount));
}

export function pluralize(count: number, one: string, many: string): string {
  return `${count} ${count === 1 ? one : many}`;
}
