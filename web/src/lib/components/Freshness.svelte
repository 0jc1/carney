<script lang="ts" module>
	import { api, unwrap } from '#lib/api/client.js';
	import type { SourceFreshness } from '#lib/api/types.js';

	const MAX_AGE_MS = 60_000;
	let cached: { at: number; promise: Promise<SourceFreshness[]> } | null = null;

	/** Freshness of every source, fetched at most once a minute across pages. */
	export function loadFreshness(): Promise<SourceFreshness[]> {
		if (!cached || Date.now() - cached.at > MAX_AGE_MS) {
			const promise = api.GET('/api/freshness').then(unwrap);
			cached = { at: Date.now(), promise };
			promise.catch(() => (cached = null));
		}
		return cached.promise;
	}
</script>

<script lang="ts">
	/** How fresh the data on this page is (UI-10). */
	import { ago, day } from '#lib/format.js';

	let { source = 'sec-insider', noun = 'Insider filings' }: { source?: string; noun?: string } =
		$props();

	let info = $state<SourceFreshness | null>(null);

	$effect(() => {
		loadFreshness()
			.then((all) => (info = all.find((s) => s.source === source) ?? null))
			.catch(() => (info = null));
	});
</script>

{#if info}
	<p class="text-xs text-muted-foreground">
		{#if info.latest_public_date}
			{noun} through
			<span class="tabular font-medium text-foreground">{day(info.latest_public_date)}</span>
			· last updated {ago(info.last_success_at)}
		{:else}
			No {noun.toLowerCase()} loaded yet: see <a href="/status" class="underline">Status</a>.
		{/if}
		{#if info.running}· updating now{/if}
	</p>
{/if}
