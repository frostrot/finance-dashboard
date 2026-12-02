/** The schema-v3 views are missing (HTTP 503): the UI must say "unavailable", never show zeros (RULINGS C5). */
export class Unavailable extends Error {
  missing: string[];
  hint: string | null;
  constructor(msg: string, missing: string[] = [], hint: string | null = null) { super(msg); this.name = "Unavailable"; this.missing = missing; this.hint = hint; }
}
export class ApiError extends Error {
  status: number;
  constructor(msg: string, status: number) { super(msg); this.name = "ApiError"; this.status = status; }
}
