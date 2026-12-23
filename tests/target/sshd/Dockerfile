# Throwaway sshd for the ssh target's tests. Built once by the controller:
#   docker build -t gavel-test-sshd:24.04 tests/target/sshd
FROM ubuntu:24.04@sha256:541f4bc68ba6724c7bbf055e3f8e9fd1be134f690a5521a22e7904249ed82f09
RUN userdel -r ubuntu && apt-get update && apt-get install -y --no-install-recommends openssh-server && rm -rf /var/lib/apt/lists/* && useradd -m -u 1000 -s /bin/bash gavel && mkdir -p /run/sshd && touch /etc/gavel-disposable
RUN printf '%s\n' 'PasswordAuthentication no' 'KbdInteractiveAuthentication no' 'PermitRootLogin no' 'AllowUsers gavel' 'UsePAM yes' > /etc/ssh/sshd_config.d/gavel.conf
CMD ["/usr/sbin/sshd", "-D", "-e"]
