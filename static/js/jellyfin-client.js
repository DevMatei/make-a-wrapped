import { JellyfinApi } from './jellyfin/api.js';
import { collectJellyfinStats } from './jellyfin/stats.js';

export class JellyfinClient {
  constructor(serverUrl, username, password) {
    this.api = new JellyfinApi(serverUrl, username, password);
  }

  async ping() {
    return this.api.ping();
  }

  async fetchCoverArt(id) {
    return this.api.fetchCoverArt(id);
  }

  async stats(progressCallback = () => {}, range = null) {
    return collectJellyfinStats(this.api, progressCallback, range);
  }
}
