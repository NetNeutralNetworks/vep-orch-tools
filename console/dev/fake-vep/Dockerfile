# A stand-in VEP for development: answers SSH and the commands the console's jobs
# run (ip netns, apt-get, dmidecode, systemctl, virsh) without being one.
FROM ubuntu:22.04
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
      openssh-server sudo python3 python3-yaml \
    && rm -rf /var/lib/apt/lists/* && mkdir -p /run/sshd \
    && useradd -m -s /bin/bash nc-admin && echo 'nc-admin:dev-device-password' | chpasswd \
    && echo 'nc-admin ALL=(ALL) NOPASSWD: ALL' > /etc/sudoers.d/nc-admin
COPY bin/ /usr/local/bin/
COPY entrypoint.sh /entrypoint.sh
RUN chmod +x /usr/local/bin/* /entrypoint.sh
ENTRYPOINT ["/entrypoint.sh"]
