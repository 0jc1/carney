<script lang="ts">
	import { page } from '$app/state';
	import Assets from './Assets.svelte';
	import Documents from './Documents.svelte';
	import Filers from './Filers.svelte';

	/** Review tabs. */
	const TABS = {
		documents: 'Unparsed reports',
		assets: 'Assets to map',
		filers: 'Unmatched filers'
	} as const;
	type Tab = keyof typeof TABS;

	const requested = $derived(page.url.searchParams.get('tab'));
	const tab = $derived<Tab>(requested && requested in TABS ? (requested as Tab) : 'documents');
</script>

<svelte:head><title>Congress reports · carney</title></svelte:head>

<div class="space-y-6">
	<div class="space-y-1">
		<p class="text-sm">
			<a href="/status" class="text-muted-foreground hover:underline">Status</a>
		</p>
		<h1 class="text-2xl font-semibold tracking-tight">Congress reports</h1>
	</div>

	<nav class="flex gap-1 border-b text-sm" aria-label="Review">
		{#each Object.entries(TABS) as [value, label] (value)}
			<a
				href="?tab={value}"
				class="-mb-px border-b-2 px-3 py-2 {tab === value
					? 'border-foreground font-medium'
					: 'border-transparent text-muted-foreground hover:text-foreground'}"
				aria-current={tab === value ? 'page' : undefined}
			>
				{label}
			</a>
		{/each}
	</nav>

	{#if tab === 'documents'}<Documents />{:else if tab === 'assets'}<Assets />{:else}<Filers />{/if}
</div>
