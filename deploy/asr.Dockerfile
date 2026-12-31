FROM ubuntu:24.04@sha256:541f4bc68ba6724c7bbf055e3f8e9fd1be134f690a5521a22e7904249ed82f09

ADD --checksum=sha256:cfbb598141bdb90dfb7a76bd15de5c8997d555a77bee979fb3c3081d945c27d4 \
    https://snapshot.ubuntu.com/ubuntu/20261231T000000Z/pool/main/g/gcc-14/libgomp1_14.2.0-4ubuntu2~24.04.2_amd64.deb /tmp/libgomp.deb
RUN dpkg -i /tmp/libgomp.deb && rm /tmp/libgomp.deb
ADD --checksum=sha256:9dfd06783e12d2d03db426fa77497f380acea847b8b3ce1c24b9d6b11b401e9b \
    https://github.com/ggml-org/llama.cpp/releases/download/b13171/llama-b13171-bin-ubuntu-x64.tar.gz /tmp/llama.tar.gz
RUN mkdir /opt/llama \
    && tar -xzf /tmp/llama.tar.gz --strip-components=1 --directory=/opt/llama \
    && rm /tmp/llama.tar.gz \
    && /opt/llama/llama-server --version

USER 10001:10001
EXPOSE 8090
ENTRYPOINT ["/opt/llama/llama-server"]
