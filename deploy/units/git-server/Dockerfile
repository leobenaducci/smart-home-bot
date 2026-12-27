# Forgejo, unmodified, plus the one thing a machine needs before it can use it:
# an account. The portal is its only client and there is nobody to fill in a
# first-run page, so start.sh makes that account from the environment.
#
# The long-support line (15, until July 2027), pinned by content. To move it:
# change the tag and the digest together and read the release notes first; its
# database only goes forward.
FROM codeberg.org/forgejo/forgejo:15.0.15-rootless@sha256:976f532ed1953db0464b45f7efacaf5a28da77b57cd2ce56fb5c00a4bc2d8507
COPY --chmod=0755 start.sh /usr/local/bin/start.sh
CMD ["/usr/local/bin/start.sh"]
