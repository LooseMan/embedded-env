terraform {
  required_providers {
    libvirt = {
      source  = "dmacvicar/libvirt"
      # 0.9系のパッチ更新だけを許可する。
      version = "~> 0.9.8"
    }
  }
}
