<script lang="ts">
	import './layout.css';
	import favicon from '#lib/assets/favicon.svg';
	import { onMount } from 'svelte';
	import { goto } from '$app/navigation';
	import { page } from '$app/state';
	import { auth } from '#lib/auth.svelte.js';
	import LoginForm from '#lib/components/LoginForm.svelte';
	import type { LayoutProps } from './$types';

	let { children }: LayoutProps = $props();

	const nav = [
		{ href: '/feed', label: 'Feed' },
		{ href: '/screeners', label: 'Screeners' },
		{ href: '/search', label: 'Search' },
		{ href: '/watchlists', label: 'Watchlists' },
		{ href: '/backtests', label: 'Backtests' },
		{ href: '/status', label: 'Status' },
		{ href: '/settings', label: 'Settings' }
	];

	let query = $state('');
	let menuOpen = $state(false);

	onMount(() => {
		void auth.refresh();
	});

	function isActive(href: string): boolean {
		return page.url.pathname === href || page.url.pathname.startsWith(href + '/');
	}

	function search(event: SubmitEvent) {
		event.preventDefault();
		const q = query.trim();
		if (q) void goto(`/search?q=${encodeURIComponent(q)}`);
	}
</script>

<svelte:head>
	<link rel="icon" href={favicon} />
	<title>carney</title>
</svelte:head>

{#if auth.checked && auth.required && !auth.authenticated}
	<LoginForm />
{:else}
	<div class="flex min-h-screen flex-col">
		<header class="sticky top-0 z-30 border-b bg-background/95 backdrop-blur">
			<div class="mx-auto flex h-14 max-w-7xl items-center gap-4 px-4">
				<a href="/feed" class="font-semibold tracking-tight">carney</a>
				<nav class="hidden items-center gap-1 md:flex" aria-label="Main">
					{#each nav as item (item.href)}
						<a
							href={item.href}
							class="rounded-md px-2.5 py-1.5 text-sm transition-colors hover:bg-muted {isActive(
								item.href
							)
								? 'bg-muted font-medium text-foreground'
								: 'text-muted-foreground'}"
							aria-current={isActive(item.href) ? 'page' : undefined}
						>
							{item.label}
						</a>
					{/each}
				</nav>
				<form class="ml-auto hidden sm:block" onsubmit={search} role="search">
					<input
						bind:value={query}
						type="search"
						placeholder="Company, ticker, insider, fund, member…"
						class="h-8 w-64 rounded-md border bg-background px-3 text-sm outline-none focus-visible:ring-2 focus-visible:ring-ring/50"
						aria-label="Search"
					/>
				</form>
				<button
					type="button"
					class="ml-auto rounded-md px-2 py-1 text-sm md:hidden"
					onclick={() => (menuOpen = !menuOpen)}
					aria-expanded={menuOpen}
					aria-label="Menu"
				>
					☰
				</button>
				{#if auth.required}
					<button
						type="button"
						class="hidden text-sm text-muted-foreground hover:text-foreground md:block"
						onclick={() => void auth.logout()}
					>
						Sign out
					</button>
				{/if}
			</div>
			{#if menuOpen}
				<nav class="border-t px-4 py-2 md:hidden" aria-label="Main (mobile)">
					{#each nav as item (item.href)}
						<a
							href={item.href}
							class="block rounded-md px-2 py-2 text-sm hover:bg-muted"
							onclick={() => (menuOpen = false)}
						>
							{item.label}
						</a>
					{/each}
				</nav>
			{/if}
		</header>

		<main class="mx-auto w-full max-w-7xl flex-1 px-4 py-6">
			{@render children()}
		</main>

		<footer class="border-t py-4 text-center text-xs text-muted-foreground">
			carney · data from public SEC and Congressional disclosures · not investment advice
		</footer>
	</div>
{/if}
