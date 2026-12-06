<script lang="ts">
	import { auth } from '#lib/auth.svelte.js';

	let password = $state('');
	let error = $state('');
	let busy = $state(false);

	async function submit(event: SubmitEvent) {
		event.preventDefault();
		busy = true;
		error = '';
		try {
			if (!(await auth.login(password))) error = 'Wrong password.';
		} finally {
			busy = false;
			password = '';
		}
	}
</script>

<div class="flex min-h-screen items-center justify-center p-4">
	<form class="w-full max-w-sm space-y-4 rounded-xl border p-6 shadow-sm" onsubmit={submit}>
		<h1 class="text-lg font-semibold">carney</h1>
		<label class="block space-y-1.5 text-sm">
			<span>Password</span>
			<input
				bind:value={password}
				type="password"
				autocomplete="current-password"
				required
				class="h-9 w-full rounded-md border bg-background px-3 outline-none focus-visible:ring-2 focus-visible:ring-ring/50"
			/>
		</label>
		{#if error}<p class="text-sm text-destructive" role="alert">{error}</p>{/if}
		<button
			type="submit"
			disabled={busy}
			class="h-9 w-full rounded-md bg-primary text-sm font-medium text-primary-foreground disabled:opacity-50"
		>
			Sign in
		</button>
	</form>
</div>
