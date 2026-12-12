export declare const DEFAULT_BASE_URL: string;

export type Provider = 'listenbrainz' | 'lastfm' | 'librefm' | 'sonosphere';
export type Preset =
  | 'this_year' | 'last_year' | 'last_12_months' | 'last_6_months'
  | 'this_month' | 'last_month' | 'specific_month' | 'specific_year' | 'custom' | 'all_time';

export interface Range {
  preset?: Preset;
  /** 1 to 12, for specific_month */
  month?: number;
  /** for specific_month and specific_year */
  year?: number;
  /** YYYY-MM-DD, for custom */
  start?: string;
  /** YYYY-MM-DD, for custom */
  end?: string;
}

export interface CustomData {
  artists?: string[];
  tracks?: string[];
  albums?: string[];
  minutes?: number | string;
  genre?: string;
  period?: { label?: string };
  /** png, jpeg or webp data url, at most 32 KiB decoded */
  artwork?: string;
}

export interface Artwork {
  provider?: Provider;
  username?: string;
  source?: 'artist' | 'release';
  fit?: 'cover' | 'contain';
  range?: Range;
  enabled?: boolean;
}

interface Common {
  /** template slug, default "black". list them with templates() */
  template?: string;
  format?: 'png' | 'svg';
  artwork?: Artwork;
  /** your own cover image, sent as multipart. png, jpeg or webp, up to 10 MiB */
  artworkFile?: Blob | ArrayBuffer | Uint8Array;
}

export interface ProviderOptions extends Common {
  provider: Provider;
  username: string;
  /** a preset name or a full range, default this_year */
  range?: Preset | Range;
  /** top items per list, 1 to 10, default 5 */
  limit?: number;
  data?: never;
}

export interface DataOptions extends Common {
  data: CustomData;
  provider?: never;
  username?: never;
  range?: never;
  limit?: never;
}

export type WrappedOptions = ProviderOptions | DataOptions;

export interface TemplateQuery {
  limit?: number;
  sort?: 'popular' | 'newest' | 'name';
  origin?: 'official' | 'community';
  category?: 'dark' | 'light' | 'minimal' | 'vibrant' | 'retro' | 'abstract' | 'bold' | 'soft';
  featured?: boolean;
  q?: string;
  cursor?: string;
}

export interface ClientOptions {
  /** your app id, sent as X-Wrapped-Client */
  client: string;
  /** another make a wrapped server, default the public one */
  baseUrl?: string;
  /** retries on 429, 503 and network errors, default 3 */
  retries?: number;
  /** per attempt, in ms, default 60000 */
  timeout?: number;
  fetch?: typeof fetch;
}

export declare class WrappedError extends Error {
  /** http status, 0 when the server couldn't be reached */
  status: number;
  /** e.g. bad_request, not_found, too_many_requests, bad_gateway, timeout, network_error */
  code: string;
  /** how to fix the request, for developers */
  hint: string;
  docs: string;
  /** seconds the server asked to wait, if it said */
  retryAfter: number | null;
}

export declare class Poster {
  bytes: Uint8Array;
  contentType: string;
  format: 'png' | 'svg';
  blob(): Blob;
  text(): string;
  base64(): string;
  dataUrl(): string;
}

export declare function buildRequest(options: Omit<WrappedOptions, 'artworkFile'>): Record<string, unknown>;

export declare class MakeAWrapped {
  constructor(options: ClientOptions);
  wrapped(options: WrappedOptions, init?: { signal?: AbortSignal }): Promise<Poster>;
  templates(query?: TemplateQuery, init?: { signal?: AbortSignal }): Promise<any>;
  template(slug: string, init?: { signal?: AbortSignal }): Promise<any>;
  previewUrl(slug: string, size?: 'sm' | 'md' | 'lg'): string;
}

export default MakeAWrapped;
