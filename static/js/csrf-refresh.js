// CSRF Token Management with Auto-Refresh
class CSRFManager {
    constructor() {
        this.token = document.querySelector('meta[name="csrf-token"]')?.getAttribute('content');
        this.refreshPromise = null;
        this.setupFetchInterceptor();
    }

    async refreshToken() {
        // Prevent multiple simultaneous refresh requests
        if (this.refreshPromise) {
            return this.refreshPromise;
        }

        this.refreshPromise = this.performTokenRefresh();
        try {
            const newToken = await this.refreshPromise;
            return newToken;
        } finally {
            this.refreshPromise = null;
        }
    }

    async performTokenRefresh() {
        // Use the original fetch (to avoid recursion) and update the meta tag
        // and Vue reactive token through the shared helper.
        this.token = await window.SpeakrCsrf.requestFreshCsrfToken();
        return this.token;
    }

    setupFetchInterceptor() {
        // csrf-core.js provides the shared token refresh and rejection check.
        // Store original fetch if not already stored
        if (!window.originalFetch) {
            window.originalFetch = window.fetch;
        }
        
        const originalFetch = window.originalFetch;
        const self = this;
        
        window.fetch = async function(url, options = {}) {
            // Skip CSRF token for the token refresh endpoint to avoid recursion
            if (url.includes('/api/csrf-token')) {
                return originalFetch(url, options);
            }

            // Add CSRF token to headers for API requests
            const newOptions = { ...options };
            if (url.startsWith('/api/') || url.startsWith('/upload') || url.startsWith('/save') || 
                url.startsWith('/recording/') || url.startsWith('/chat') || url.startsWith('/speakers')) {
                
                newOptions.headers = {
                    'X-CSRFToken': self.token,
                    ...newOptions.headers
                };
            }

            // Make the request
            let response = await originalFetch(url, newOptions);

            // Check for CSRF token expiration
            if ((response.status === 400 || response.status === 403) && 
                (url.startsWith('/api/') || url.startsWith('/upload') || url.startsWith('/save') || 
                 url.startsWith('/recording/') || url.startsWith('/chat') || url.startsWith('/speakers'))) {
                
                let isCSRFError = false;
                try {
                    isCSRFError = await window.SpeakrCsrf.isCsrfResponseRejection(response);
                } catch (parseError) {
                    console.warn('Could not parse error response for CSRF check:', parseError);
                }

                if (isCSRFError) {
                    console.log('CSRF token expired, attempting refresh and retry...');

                    try {
                        // Refresh the token
                        await self.refreshToken();

                        // Retry the original request with the new token
                        newOptions.headers['X-CSRFToken'] = self.token;
                        response = await originalFetch(url, newOptions);

                        if (response.ok) {
                            console.log('Request succeeded after CSRF token refresh');
                        } else {
                            console.warn('Request still failed after CSRF token refresh:', response.status);
                        }
                    } catch (refreshError) {
                        console.error('Failed to refresh CSRF token during retry:', refreshError);
                        // Return the original failed response
                    }
                }
            }

            return response;
        };
    }

    // Method to manually get current token
    getToken() {
        return this.token;
    }

    // Method to manually refresh token (for periodic refresh)
    async manualRefresh() {
        try {
            await this.refreshToken();
            return true;
        } catch (error) {
            console.error('Manual CSRF token refresh failed:', error);
            return false;
        }
    }
}

// Initialize CSRF manager when DOM is loaded
document.addEventListener('DOMContentLoaded', () => {
    window.csrfManager = new CSRFManager();
    
    // Set up periodic token refresh every 45 minutes (before 1-hour expiration)
    setInterval(() => {
        if (window.csrfManager) {
            console.log('Performing periodic CSRF token refresh...');
            window.csrfManager.manualRefresh();
        }
    }, 45 * 60 * 1000); // 45 minutes
});
