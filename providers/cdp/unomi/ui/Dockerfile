FROM caddy:2-alpine
COPY src/ /srv/
CMD ["caddy", "file-server", "--root", "/srv", "--listen", ":80"]
