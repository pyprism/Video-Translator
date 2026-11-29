# Deploy to a VPS

Ansible installs Docker (if missing), creates the deployment user if it does not exist (an existing account keeps its shell and settings; it only gets the SSH key and `docker` group if you enable those), clones this project from GitHub into `<deploy_dir>/src`, writes `.env` there and starts it with Docker Compose.

**You need:** Ansible on your machine (tested with `ansible-core` 2.21; older versions may need `sshpass` for password login); a Debian or Ubuntu VPS with at least 4 GB RAM and 10 GB free disk is a sensible minimum; an Ollama server the VPS can reach. The VPS also needs access to github.com.

**Only pushed commits are deployed.** Local or uncommitted changes never reach the server.

```bash
cd deployment
cp inventories/production/group_vars/all/secret.yaml.example \
   inventories/production/group_vars/all/secret.yaml
# edit secret.yaml
ssh -p 22 root@YOUR_VPS exit          # once, to verify and accept the host key
ansible-playbook -i inventories/production deploy.yaml -K
```

`-K` asks for the sudo password. Press Enter if you log in as root or have passwordless sudo.

To ship new code, push it and run the same command again; run it again for changed settings too. The last message shows the deployed commit. Edits made to the checkout on the server are overwritten. Uploads, the database and models live in a Docker volume and are kept. After a successful start, replaced images of this project and build cache unused for a week are removed (`docker_prune: false` turns this off).

`deploy_dir` must be a directory of its own: the playbook refuses system or home directories and directories holding other files.

If you encrypt the secrets (`ansible-vault encrypt .../secret.yaml`), add `--ask-vault-pass`.

## Which code is deployed

By default the repository's default branch on GitHub. To pick a branch, tag, commit or fork, set in `secret.yaml`:

```yaml
git_version: v1.0.0
git_repo: https://github.com/you/Video-Translator.git
```

If you deployed an earlier version of this playbook, which copied files, the old copies and the old `.env` in `deploy_dir` are removed. Data is kept: it is in Docker volumes.

## Login options

| In `secret.yaml` | Result |
|---|---|
| `vps_ssh_password` set | password login |
| `vps_ssh_password: ""` | SSH key login |
| `deploy_user_public_key_file` set | you can then `ssh deploy@vps` without a password |

Password login on the server is not disabled.

## Tailscale

Set `app_env.TS_AUTHKEY` and the playbook starts a Tailscale container that the app shares its network with. Then:

- `OLLAMA_URL` can be a tailnet name, e.g. `http://my-box.tailnet-name.ts.net:11434`.
- Devices on your tailnet can open the admin panel at `http://video-translator:8000` (traffic is encrypted by Tailscale; keep `COOKIE_SECURE: "false"` for this address).

The VPS needs `/dev/net/tun` (some container-based VPS plans lack it). The login is stored in a volume; if the node expires or is removed, create a new key, run `docker compose -p video-translator down`, delete the `video-translator_tailscale-state` volume and deploy again. Consider disabling key expiry for this node in the Tailscale admin console. Tailscale does not make share links public to people outside your tailnet.

## Making it reachable

By default the app listens only on the VPS itself. For public share links, put an HTTPS reverse proxy (Caddy, nginx) in front of `127.0.0.1:8000`, then set `PUBLIC_BASE_URL` and `COOKIE_SECURE: "true"`. This playbook does not set up the proxy.

Two proxy settings matter:

- **Upload size.** nginx rejects bodies over 1 MB by default (error 413). Set it to at least `MAX_REQUEST_MB` (default 1000):

  ```nginx
  location / {
      client_max_body_size 1100m;
      proxy_request_buffering off;
      proxy_set_header Host $host;
      proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
      proxy_set_header X-Forwarded-Proto $scheme;
      proxy_pass http://127.0.0.1:8000;
  }
  ```

- **Login limit.** Without `FORWARDED_ALLOW_IPS` every visitor looks like the proxy, so anyone can lock you out for five minutes. The app runs in Docker, so it sees a proxy on the VPS as the Docker gateway:
  `docker network inspect video-translator_default -f '{{ (index .IPAM.Config 0).Gateway }}'`. Put that address in `app_env.FORWARDED_ALLOW_IPS` and deploy again. Never use `*` while the port is open to the internet.

`BIND_ADDRESS: "0.0.0.0"` exposes plain HTTP directly. Docker-published ports bypass `ufw` rules.

## On the server

```bash
cd /opt/video-translator/src
docker compose -p video-translator logs -f
docker compose -p video-translator down      # stop; add -v only to DELETE all data
```

Backups: see [Backup and restore](../README.md#backup-and-restore) (run them in `<deploy_dir>/src`, using `docker compose -p video-translator`).
