/** Sign-in state. Auth is only required when the UI is exposed beyond localhost (NF-S1). */
class AuthState {
	checked = $state(false);
	required = $state(false);
	authenticated = $state(true);

	async refresh(): Promise<void> {
		try {
			const res = await fetch('/api/auth/session');
			if (res.ok) {
				const body = (await res.json()) as { auth_required: boolean; authenticated: boolean };
				this.required = body.auth_required;
				this.authenticated = body.authenticated;
			}
		} finally {
			this.checked = true;
		}
	}

	signedOut(): void {
		this.required = true;
		this.authenticated = false;
	}

	async login(password: string): Promise<boolean> {
		const res = await fetch('/api/auth/login', {
			method: 'POST',
			headers: { 'content-type': 'application/json' },
			body: JSON.stringify({ password })
		});
		if (res.ok) this.authenticated = true;
		return res.ok;
	}

	async logout(): Promise<void> {
		await fetch('/api/auth/logout', { method: 'POST' });
		await this.refresh();
	}
}

export const auth = new AuthState();
