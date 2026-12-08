# ERPNext nguyen ban + Frappe HR (hrms v16.60.1) + penta_portal.
FROM frappe/erpnext:v16.61.0

ENV PATH="/home/frappe/.nvm/current/bin:${PATH}"

WORKDIR /home/frappe/frappe-bench

# Cai dat Frappe HR (hrms v16.60.1) va build assets Desk + Employee Portal (/hrms)
RUN git clone --depth 1 --branch v16.60.1 https://github.com/frappe/hrms.git /home/frappe/frappe-bench/apps/hrms \
 && uv pip install --python /home/frappe/frappe-bench/env/bin/python --no-deps -e /home/frappe/frappe-bench/apps/hrms \
 && cd /home/frappe/frappe-bench/apps/hrms \
 && (yarn install --frozen-lockfile || yarn install) \
 && cd /home/frappe/frappe-bench \
 && ls -1 apps > sites/apps.txt \
 && ln -sfn /home/frappe/frappe-bench/assets /home/frappe/frappe-bench/sites/assets \
 && bench build --app hrms --production \
 && rm -rf /home/frappe/frappe-bench/apps/hrms/node_modules \
           /home/frappe/frappe-bench/apps/hrms/frontend/node_modules \
           /home/frappe/frappe-bench/apps/hrms/roster/node_modules \
           /home/frappe/.cache/yarn

COPY --chown=frappe:frappe penta_portal /home/frappe/frappe-bench/apps/penta_portal

# Khai bao duong dan Python cho penta_portal va xac minh import + assets hrms
RUN /home/frappe/frappe-bench/env/bin/python -c "import site,pathlib; pathlib.Path(site.getsitepackages()[0],'penta_portal.pth').write_text('/home/frappe/frappe-bench/apps/penta_portal\n')" \
 && /home/frappe/frappe-bench/env/bin/python -c "import hrms, penta_portal, penta_portal.hr_ai; print('hrms', hrms.__version__, 'penta_portal', penta_portal.__version__)" \
 && test -L /home/frappe/frappe-bench/assets/hrms
