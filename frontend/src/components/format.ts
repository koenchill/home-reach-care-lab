const TZ = "America/New_York"; // the API reports visit times in the service timezone

export function formatDateTime(iso: string): string {
  return new Intl.DateTimeFormat("en-US", { timeZone: TZ, dateStyle: "medium", timeStyle: "short" }).format(new Date(iso));
}

export function list(items: string[]): string {
  return items.join(", ");
}
