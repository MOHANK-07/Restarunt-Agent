/**
 * Small runtime decoders for backend responses. A response is checked at the
 * trust boundary before the UI sees it; unknown extra fields are ignored so a
 * newer backend can add fields. Errors name the field path, never its value.
 */

export class DecodeError extends Error {
  constructor(
    readonly path: string,
    readonly expected: string,
  ) {
    super(`Invalid response at ${path}: expected ${expected}`);
    this.name = "DecodeError";
  }
}

export type Decoder<T> = (input: unknown, path: string) => T;

export type Decoded<D> = D extends Decoder<infer T> ? T : never;

export const string: Decoder<string> = (input, path) => {
  if (typeof input !== "string") throw new DecodeError(path, "string");
  return input;
};

export const boolean: Decoder<boolean> = (input, path) => {
  if (typeof input !== "boolean") throw new DecodeError(path, "boolean");
  return input;
};

/** A safe integer within [min, max]. */
export function integer(min = Number.MIN_SAFE_INTEGER, max = Number.MAX_SAFE_INTEGER): Decoder<number> {
  return (input, path) => {
    if (typeof input !== "number" || !Number.isSafeInteger(input) || input < min || input > max) {
      throw new DecodeError(path, `integer from ${min} to ${max}`);
    }
    return input;
  };
}

export const count = integer(0);

export function literal<const T extends readonly (string | number | boolean)[]>(...values: T): Decoder<T[number]> {
  return (input, path) => {
    if (!values.includes(input as T[number])) throw new DecodeError(path, `one of ${values.join(", ")}`);
    return input as T[number];
  };
}

export function pattern(re: RegExp, label: string): Decoder<string> {
  return (input, path) => {
    if (typeof input !== "string" || !re.test(input)) throw new DecodeError(path, label);
    return input;
  };
}

export function nullable<T>(decoder: Decoder<T>): Decoder<T | null> {
  return (input, path) => (input === null ? null : decoder(input, path));
}

/** Missing or null both read as null (the backend may omit defaulted fields). */
export function optionalNullable<T>(decoder: Decoder<T>): Decoder<T | null> {
  return (input, path) => (input === null || input === undefined ? null : decoder(input, path));
}

export function withDefault<T>(decoder: Decoder<T>, fallback: T): Decoder<T> {
  return (input, path) => (input === undefined ? fallback : decoder(input, path));
}

export function array<T>(decoder: Decoder<T>, maxLength = 10_000): Decoder<T[]> {
  return (input, path) => {
    if (!Array.isArray(input) || input.length > maxLength) throw new DecodeError(path, "array");
    return input.map((item, index) => decoder(item, `${path}[${index}]`));
  };
}

const hasOwn = (target: object, key: string) => Object.prototype.hasOwnProperty.call(target, key);

export function isRecord(input: unknown): input is Record<string, unknown> {
  return typeof input === "object" && input !== null && !Array.isArray(input);
}

export function object<S extends Record<string, Decoder<unknown>>>(shape: S): Decoder<{ [K in keyof S]: Decoded<S[K]> }> {
  return (input, path) => {
    if (!isRecord(input)) throw new DecodeError(path, "object");
    const out: Record<string, unknown> = {};
    for (const key of Object.keys(shape)) {
      out[key] = shape[key](hasOwn(input, key) ? input[key] : undefined, `${path}.${key}`);
    }
    return out as { [K in keyof S]: Decoded<S[K]> };
  };
}

export function record<T>(decoder: Decoder<T>, maxKeys = 200): Decoder<Record<string, T>> {
  return (input, path) => {
    if (!isRecord(input)) throw new DecodeError(path, "object");
    const keys = Object.keys(input);
    if (keys.length > maxKeys) throw new DecodeError(path, `at most ${maxKeys} fields`);
    const out: Record<string, T> = Object.create(null);
    for (const key of keys) out[key] = decoder(input[key], `${path}.${key}`);
    return out;
  };
}

/** A tagged union: picks the decoder by the value of `tag`. */
export function tagged<K extends string, M extends Record<string, Decoder<unknown>>>(
  tag: K,
  members: M,
): Decoder<Decoded<M[keyof M]>> {
  return (input, path) => {
    if (!isRecord(input)) throw new DecodeError(path, "object");
    const value = input[tag];
    if (typeof value !== "string" || !hasOwn(members, value)) {
      throw new DecodeError(`${path}.${tag}`, `one of ${Object.keys(members).join(", ")}`);
    }
    return members[value](input, path) as Decoded<M[keyof M]>;
  };
}

export function map<A, B>(decoder: Decoder<A>, convert: (value: A, path: string) => B): Decoder<B> {
  return (input, path) => convert(decoder(input, path), path);
}

/** Runs a decoder on the top-level value. */
export function decode<T>(decoder: Decoder<T>, input: unknown, root = "response"): T {
  return decoder(input, root);
}
