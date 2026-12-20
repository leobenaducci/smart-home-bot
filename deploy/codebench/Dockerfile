# The coding benchmark's sandbox: one container per attempt at one problem.
#
# The model drives omp (oh-my-pi), and omp runs whatever shell commands the
# model writes. Here, that is a throwaway container holding the toolchain, the
# problems and nothing of the house's: no host directory is mounted, it runs as
# an unprivileged user, and it is removed when the attempt ends. (bubblewrap
# would have been lighter; this host restricts unprivileged user namespaces.)
#
# omp is what runs the Programmer's turns on the house's own model, so a model
# is measured in the harness it would really work in. Pinned by version and
# checksum; move both when the house's omp moves.
#
# The build context is staged by admin/codebench.py, not this directory: it
# holds each problem's starting files and nothing else. The hidden tests and
# the reference solutions never enter the image -- the model can run `find /`
# -- and the hidden tests arrive on stdin, which solve.py reads before omp
# starts.
FROM python:3.12-slim

ARG OMP_VERSION=19.7.0
ARG OMP_SHA256=105989583211dddb13a9c56c0e671f380e33f15ab7f7e4a04250e7eaa441a216

RUN apt-get update \
 && apt-get install -y --no-install-recommends g++ make git ca-certificates curl \
 && rm -rf /var/lib/apt/lists/* \
 && pip install --no-cache-dir pytest==8.4.2 \
 && curl -fsSL -o /usr/local/bin/omp \
      "https://github.com/can1357/oh-my-pi/releases/download/v${OMP_VERSION}/omp-linux-x64" \
 && echo "${OMP_SHA256}  /usr/local/bin/omp" | sha256sum -c - \
 && chmod 0755 /usr/local/bin/omp \
 && useradd -m -u 1000 bench

COPY solve.py /bench/solve.py
COPY problems /bench/problems

USER bench
WORKDIR /home/bench
ENTRYPOINT ["python3", "/bench/solve.py"]
