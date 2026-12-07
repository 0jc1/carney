import createClient, { type Middleware } from 'openapi-fetch';
import { auth } from '#lib/auth.svelte.js';
import type { paths } from './schema';

/** Typed client for the carney JSON API. Types are generated from the backend's OpenAPI schema
 * with `npm run gen:api`, so frontend and backend stay in sync. */
export const api = createClient<paths>({
	baseUrl: typeof window === 'undefined' ? '' : window.location.origin
});

const handleUnauthorized: Middleware = {
	onResponse({ response }) {
		if (response.status === 401) auth.signedOut();
		return response;
	}
};
api.use(handleUnauthorized);

/** Throw on API errors so pages can render a single error state. */
export function unwrap<T>(result: { data?: T; error?: unknown; response: Response }): T {
	if (result.error !== undefined || result.data === undefined) {
		const detail =
			result.error && typeof result.error === 'object' && 'detail' in result.error
				? String(result.error.detail)
				: result.response.statusText;
		throw new Error(`${result.response.status} ${detail}`);
	}
	return result.data;
}
