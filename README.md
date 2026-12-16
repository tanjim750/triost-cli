# Triost CLI

A modular Python CLI and library for infrastructure management, server provisioning, and hosting automation.

Triost CLI provides reusable infrastructure management modules designed to operate independently or integrate with the future Triost management platform.

## Features

### Planned

- Proxmox REST API integration.
- Remote command execution through QEMU Guest Agent.
- Virtual machine provisioning and management.
- CloudPanel installation and configuration.
- Gateway and domain management.
- Automated WordPress website provisioning.
- Website metadata management using SQLite.
- Website activation and suspension.
- Automated website expiration management.

## Architecture

Triost CLI follows a library-first, CLI-second architecture. Each module maintains a clearly defined responsibility and can be independently reused by other applications.

```text
CLI / External Applications
           │
     Service Modules
           │
   Proxmox REST API Client
           │
   Proxmox Infrastructure
```

The Proxmox client provides generic API operations and remote command execution without depending on higher-level service modules.

## Technology Stack

- Python
- Proxmox REST API
- QEMU Guest Agent
- CloudPanel
- HAProxy
- SQLite

## Configuration

Environment-specific settings are managed through a `.env` file.

- API connection settings
- Authentication credentials
- TLS certificate configuration
- Request and execution timeouts

VM IDs must be explicitly provided for VM-specific operations.

## Design Principles

- Separation of concerns.
- Single responsibility principle.
- Modular and reusable components.
- One-way module dependencies.
- Environment-based configuration.
- Secure authentication and communication.
- Minimal external dependencies.
- CLI-independent business logic.

## Security

- API credentials must never be committed to version control.
- TLS certificate verification must remain enabled.
- API permissions must follow the principle of least privilege.
- Infrastructure operations must use explicit targets.
- Sensitive information must not appear in logs or error messages.

## Project Status

Under active development.

Triost CLI is intended to serve as the foundational library and command-line interface for the future Triost infrastructure and hosting management platform.

---

Developed by **TriZync Solution**.